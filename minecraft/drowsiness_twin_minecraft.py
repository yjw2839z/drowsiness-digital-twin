# -*- coding: utf-8 -*-
"""
졸음 감지 디지털 트윈 - Minecraft 제어 (PC)

수업 코드 'Section 5. 디지털 트윈 구현-표정인식 AIoT 디바이스를 활용한 Minecraft 제어.py' 를 기반으로
감정 → 블록 매핑을 '졸음 상태 → 책상 공부방' 표현으로 바꾸고, 가상 → 현실 피드백을 추가했습니다.

[현실 → 가상]  Mobius drowsiness 컨테이너 MQTT 알림 수신
   - 정상(awake)  : 책상 위 상태 블록 = 초록 양털
   - 졸음(drowsy) : 상태 블록 = 빨강 양털, 경고등(발광석) 켜짐, 채팅 경고, 누적 횟수만큼 옆에 빨간 탑 쌓기
[가상 → 현실]  책상 위 '확인 블록(금 블록)'을 검으로 우클릭(또는 채팅 "확인")
   - Mobius ack 컨테이너에 데이터 생성 → 라즈베리파이가 받아서 화면 경고/부저 해제
   - 라즈베리파이가 event=ack 를 다시 저장 → 마인크래프트 경고등 꺼짐 (피드백 확인)

필요 패키지: pip install mcpi requests paho-mqtt
"""

import json
import queue
import time
from datetime import datetime

import requests
import paho.mqtt.client as mqtt
from mcpi.minecraft import Minecraft
from mcpi.connection import RequestError

# ========= Mobius / MQTT 설정 (본인 서버 값으로 수정) =========
MOBIUS_HOST = "172.30.1.61"   # 나의 IoT 서버(Mobius) 주소
HTTP_PORT   = 7579
CSE_BASE    = "Mobius"
# (Section 5 의 CSE_ID 는 MQTT 토픽 와일드카드로 대체)
MQTT_HOST   = MOBIUS_HOST
MQTT_PORT   = 1883

AE_NAME     = "Aiot_DEMO"     # &Cube conf.js 의 ae.name 과 같아야 함
AE_ID       = f"S{AE_NAME}"
CLIENT_ID   = "drowsiness_twin"

CNT_STATE   = "drowsiness"      # 라즈베리파이가 저장하는 상태 컨테이너
CNT_ACK     = "ack"             # 마인크래프트가 저장하는 확인 컨테이너
SUB_RN      = "sub_drowsiness"

# ========= 책상(디지털 트윈 공간) 위치 =========
# DESK_POS = None 이면 프로그램 시작 시 플레이어 앞(+2, 0, +2)에 책상을 만든다.
# 고정 좌표에 두고 싶으면 mcpi 좌표로 (x, y, z) 입력 (Section 3/4 의 correct_pos() 로 변환한 값)
DESK_POS = None
DESK_OFFSET_FROM_PLAYER = (2, 0, 2)
MAX_TOWER = 20                  # 누적 횟수 탑 최대 높이

# ========= 블록 ID (mcpi / RaspberryJuice 레거시 ID) =========
PLANKS      = (5, 0)    # 참나무 판자 (책상)
WOOL_GREEN  = (35, 5)   # 연두 양털 (정상)
WOOL_RED    = (35, 14)  # 빨강 양털 (졸음)
WOOL_GRAY   = (35, 8)   # 회색 양털 (연결 대기)
GLOWSTONE   = (89, 0)   # 발광석 (경고등)
GOLD_BLOCK  = (41, 0)   # 금 블록 (확인 버튼)
TOWER_BLOCK = (35, 14)  # 누적 횟수 탑
AIR         = (0, 0)

# ========= Minecraft 연결 =========
mc = Minecraft.create()  # 동일 PC면 기본값(localhost, 4711)

# MQTT 콜백(별도 스레드) → 메인 스레드로 메시지 전달 (mcpi 연결은 한 스레드에서만 사용)
msg_queue = queue.Queue()


# ===================================================================
# 데이터 파싱
# ===================================================================
def parse_con(con):
    """Mobius con 값을 dict 로 변환. JSON 문자열/딕셔너리/단순 문자열('drowsy') 모두 처리"""
    if isinstance(con, dict):
        return con
    text = str(con).strip()
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    except (ValueError, TypeError):
        pass
    if text in ("drowsy", "awake"):
        return {"event": text, "state": text}
    return {"event": "unknown", "raw": text}


def parse_notification(payload_bytes):
    """oneM2M MQTT 알림에서 m2m:cin 의 con 을 꺼낸다 (Section 5 와 같은 경로)"""
    payload = json.loads(payload_bytes.decode("utf-8"))
    cin = payload["pc"]["m2m:sgn"]["nev"]["rep"]["m2m:cin"]
    return parse_con(cin["con"])


# ===================================================================
# 디지털 트윈 공간(책상) 그리기
# ===================================================================
class DeskTwin:
    """책상 위 블록들로 사용자의 상태를 표현하는 가상 모델"""

    def __init__(self, mc, origin):
        self.mc = mc
        self.x, self.y, self.z = origin          # 책상 왼쪽 끝 (바닥 높이)
        self.status_pos = (self.x + 1, self.y + 1, self.z)   # 상태 블록 (책상 가운데 위)
        self.lamp_pos   = (self.x + 1, self.y + 2, self.z)   # 경고등 (상태 블록 위)
        self.button_pos = (self.x,     self.y + 1, self.z)   # 확인 블록 (책상 왼쪽 위)
        self.tower_base = (self.x + 3, self.y,     self.z)   # 누적 횟수 탑 (책상 오른쪽)
        self.state = "unknown"
        self.count = 0
        self.alarm = False

    def set(self, pos, blk):
        self.mc.setBlock(pos[0], pos[1], pos[2], blk[0], blk[1])

    def build(self):
        x, y, z = self.x, self.y, self.z
        # 주변 정리 후 책상(판자 3칸) 만들기
        self.mc.setBlocks(x - 1, y, z - 1, x + 4, y + MAX_TOWER + 1, z + 1, AIR[0])
        self.mc.setBlocks(x, y, z, x + 2, y, z, PLANKS[0], PLANKS[1])
        self.set(self.button_pos, GOLD_BLOCK)
        self.set(self.status_pos, WOOL_GRAY)
        self.set(self.lamp_pos, AIR)

    def show_state(self, state):
        self.state = state
        self.set(self.status_pos, WOOL_RED if state == "drowsy" else WOOL_GREEN)

    def show_alarm(self, on):
        self.alarm = on
        self.set(self.lamp_pos, GLOWSTONE if on else AIR)

    def show_count(self, count):
        """누적 졸음 횟수만큼 탑 쌓기"""
        self.count = count
        bx, by, bz = self.tower_base
        self.mc.setBlocks(bx, by, bz, bx, by + MAX_TOWER, bz, AIR[0])
        h = min(count, MAX_TOWER)
        if h > 0:
            self.mc.setBlocks(bx, by, bz, bx, by + h - 1, bz, TOWER_BLOCK[0], TOWER_BLOCK[1])

    def is_button(self, pos):
        return (pos.x, pos.y, pos.z) == self.button_pos


# ===================================================================
# Mobius (oneM2M) 요청
# ===================================================================
def mobius_headers(ty=None, ri="ri-twin"):
    h = {"Accept": "application/json", "X-M2M-RI": ri, "X-M2M-Origin": AE_ID}
    if ty is not None:
        h["Content-Type"] = f"application/vnd.onem2m-res+json; ty={ty}"
    return h


def ensure_subscription():
    """drowsiness 컨테이너에 구독 생성 (새 데이터가 생기면 MQTT 로 알림)"""
    url = f"http://{MOBIUS_HOST}:{HTTP_PORT}/{CSE_BASE}/{AE_NAME}/{CNT_STATE}"
    payload = {
        "m2m:sub": {
            "rn": SUB_RN,
            "enc": {"net": [3]},                               # 새 데이터(CIN) 생성 알림
            "nu": [f"mqtt://{MQTT_HOST}/{AE_ID}?ct=json"],     # MQTT 로 알림 받기
            "exc": 0,
        }
    }
    res = requests.post(url, headers=mobius_headers(ty=23, ri="ri-sub"), json=payload, timeout=5)
    if res.status_code == 201:
        print("[SUB] created")
    elif res.status_code == 409:
        print("[SUB] already exists → OK")
    else:
        print(f"[SUB-ERROR] {res.status_code} {res.text}")


def get_latest_state():
    """시작할 때 drowsiness 컨테이너 최신값으로 트윈 상태 맞추기"""
    url = f"http://{MOBIUS_HOST}:{HTTP_PORT}/{CSE_BASE}/{AE_NAME}/{CNT_STATE}/la"
    try:
        res = requests.get(url, headers=mobius_headers(ri="ri-la"), timeout=5)
        if res.status_code == 200:
            return parse_con(res.json()["m2m:cin"]["con"])
    except (requests.RequestException, KeyError, ValueError) as e:
        print(f"[LA-ERROR] {e}")
    return None


def send_ack(source, entity_id):
    """가상 → 현실: ack 컨테이너에 확인 신호 생성"""
    url = f"http://{MOBIUS_HOST}:{HTTP_PORT}/{CSE_BASE}/{AE_NAME}/{CNT_ACK}"
    con = json.dumps({"from": "minecraft", "by": source, "entity": entity_id,
                      "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False)
    try:
        res = requests.post(url, headers=mobius_headers(ty=4, ri="ri-ack"),
                            json={"m2m:cin": {"con": con}}, timeout=5)
        print(f"[ACK] sent ({res.status_code})")
        return res.status_code == 201
    except requests.RequestException as e:
        print(f"[ACK-ERROR] {e}")
        return False


# ===================================================================
# 플레이어 위치
# ===================================================================
def get_player_pos():
    """플레이어 현재 좌표(기본 바인딩 → 없으면 첫 접속자) - Section 5 와 동일"""
    try:
        return mc.player.getTilePos()
    except Exception:
        pass
    ids_csv = mc.conn.sendReceive(b"world.getPlayerIds")
    ids = [int(x) for x in ids_csv.split(b",") if x]
    if not ids:
        raise RequestError(b"no players online")
    return mc.entity.getTilePos(ids[0])


# ===================================================================
# 이벤트 처리 (현실 → 가상)
# ===================================================================
def apply_event(twin, data):
    event = data.get("event", "unknown")
    state = data.get("state", twin.state)
    count = int(data.get("count", twin.count) or 0)
    print(f"[NOTI] event={event} state={state} count={count} time={data.get('time')}")

    if event == "start":
        twin.show_state("awake")
        twin.show_alarm(False)
        twin.show_count(count)
        mc.postToChat("[졸음 감지] 라즈베리파이 연결됨 - 상태 모니터링 시작")
    elif event == "drowsy":
        twin.show_state("drowsy")
        twin.show_alarm(True)
        twin.show_count(count)
        mc.postToChat(f"[졸음 감지] 졸음이 감지되었습니다! (누적 {count}회, {data.get('time', '')})")
        mc.postToChat("[졸음 감지] 금 블록을 검으로 우클릭하거나 채팅에 '확인'을 입력하세요")
    elif event == "awake":
        twin.show_state("awake")
        mc.postToChat("[졸음 감지] 눈을 떴습니다 - 정상 상태")
    elif event == "ack":
        twin.show_alarm(False)
        twin.show_state(state)
        mc.postToChat("[졸음 감지] 확인 완료 - 라즈베리파이 경고가 해제되었습니다")
    else:
        print(f"[NOTI] 알 수 없는 데이터: {data}")


# ===================================================================
# MQTT
# ===================================================================
def on_message(client, userdata, msg):
    try:
        msg_queue.put(parse_notification(msg.payload))
    except Exception as e:
        print("[PARSE-ERROR]", e)


def make_mqtt_client():
    # paho-mqtt 2.x 는 CallbackAPIVersion 을 꼭 넣어야 함 (1.x 도 동작하도록 처리)
    try:
        return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=CLIENT_ID, clean_session=True)
    except AttributeError:
        return mqtt.Client(client_id=CLIENT_ID, clean_session=True)


# ===================================================================
# 실행
# ===================================================================
if __name__ == "__main__":
    # 1) 책상 트윈 만들기
    if DESK_POS is None:
        p = get_player_pos()
        dx, dy, dz = DESK_OFFSET_FROM_PLAYER
        origin = (p.x + dx, p.y + dy, p.z + dz)
    else:
        origin = DESK_POS
    twin = DeskTwin(mc, origin)
    twin.build()
    mc.postToChat(f"[졸음 감지] 디지털 트윈 책상 생성: {origin}")

    # 2) 현재 상태 동기화
    latest = get_latest_state()
    if latest:
        twin.show_state(latest.get("state", "awake"))
        twin.show_count(int(latest.get("count", 0) or 0))

    # 3) Mobius 구독 + MQTT 수신 시작
    ensure_subscription()
    client = make_mqtt_client()
    client.on_message = on_message
    client.connect(MQTT_HOST, MQTT_PORT, 60)
    # Section 5 토픽(/oneM2M/req/Mobius2/SAIDLab-Test/json)을 포함하되,
    # cseid 가 Mobius2 가 아니어도 받도록 + 와일드카드 사용 (토픽을 두 개 걸면 알림이 두 번 올 수 있어 하나만 구독)
    topic = f"/oneM2M/req/+/{AE_ID}/#"
    client.subscribe(topic, qos=0)
    client.loop_start()
    print(f"[MQTT] Subscribed : {topic}")

    mc.events.clearAll()
    last_ack = 0.0

    # 4) 메인 루프: 알림 처리 + 확인 블록/채팅 확인
    try:
        while True:
            while not msg_queue.empty():
                try:
                    apply_event(twin, msg_queue.get_nowait())
                except Exception as e:
                    print(f"[MC-ERROR] {e}")

            acks = []
            for hit in mc.events.pollBlockHits():           # 검으로 우클릭
                if twin.is_button(hit.pos):
                    acks.append(("block_hit", hit.entityId))
            for chat in mc.events.pollChatPosts():           # 채팅 명령
                text = chat.message.strip().lower()
                if text in ("확인", "ok"):
                    acks.append(("chat", chat.entityId))
                elif text in ("상태", "status"):
                    mc.postToChat(f"[졸음 감지] 현재 {twin.state}, 누적 {twin.count}회, 경고 {'ON' if twin.alarm else 'OFF'}")

            if acks and time.time() - last_ack > 1.0:         # 연타 방지
                last_ack = time.time()
                source, entity = acks[0]
                if send_ack(source, entity):
                    mc.postToChat("[졸음 감지] 확인 신호 전송 → 라즈베리파이")

            time.sleep(0.1)
    except KeyboardInterrupt:
        pass
    finally:
        client.loop_stop()
        client.disconnect()
        print("[END] 디지털 트윈 종료")
