# -*- coding: utf-8 -*-
"""
눈 깜빡임 인식 기반 졸음 감지 AIoT 디바이스 (Raspberry Pi 5)

기존 facial_recognition.py 의 구조(웹캠 입력 → 인식 → &Cube TAS 소켓 전송)를 그대로 쓰고,
표정 분류 CNN 모델을 MediaPipe Face Landmarker 로 교체했습니다.

  1) 인지 : MediaPipe Face Landmarker 로 얼굴 랜드마크 + 블렌드셰이프(eyeBlinkLeft/Right) 점수 계산
  2) 판단 : 양쪽 눈 감김 점수가 기준값 이상인 상태가 2초 이상 유지되면 졸음(drowsy)
  3) 실행 : &Cube(TAS, 127.0.0.1:3105)를 통해 Mobius 의 drowsiness 컨테이너에 상태 저장
            + 라즈베리파이 화면(필요하면 부저)에 졸음 경고 표시
  4) 피드백 : 마인크래프트에서 '확인 블록'을 누르면 Mobius ack 컨테이너에 데이터가 생기고,
              이 프로그램이 그 값을 받아 경고를 해제한 뒤 결과(event=ack)를 다시 Mobius 에 저장

실행 예)
  python drowsiness_detection.py            # 기본 실행
  python drowsiness_detection.py -fl        # 카메라 좌우 반전
  python drowsiness_detection.py --log      # 실험용 CSV 기록(logs/ 폴더)
  python drowsiness_detection.py --no-tas   # &Cube 없이 화면만 테스트
"""

# ===================== 라이브러리 불러오기 =====================
import argparse   # 명령줄 옵션 처리
import csv        # 실험 데이터 CSV 저장
import json       # Mobius 로 보낼 데이터(JSON) 만들기
import math       # EAR 계산(거리)
import os         # 경로 처리
import socket     # &Cube TAS 소켓 통신
import threading  # ack(확인 신호) 조회를 위한 백그라운드 스레드
import time       # 시간 측정
from datetime import datetime

import cv2                      # OpenCV: 카메라, 화면 표시
import requests                 # Mobius HTTP 조회(ack)
import mediapipe as mp          # MediaPipe
from mediapipe.tasks import python as mp_python
from mediapipe.tasks.python import vision

# ===================== 환경 설정 (본인 환경에 맞게 수정) =====================
# &Cube TAS 소켓 (라즈베리파이 안에서 node thyme.js 로 실행 중인 &Cube)
TAS_HOST = "127.0.0.1"
TAS_PORT = 3105

# Mobius 서버 (ack 컨테이너 조회용) - &Cube conf.js 의 cse.host / ae.name 과 같아야 함
MOBIUS_HOST = "192.168.0.105"   # ← 나의 Mobius 서버 IP
MOBIUS_PORT = 7579
CSE_BASE    = "Mobius"
AE_NAME     = "AIDLab-Test"     # ← conf.js 의 ae.name
AE_ID       = "S" + AE_NAME     # &Cube 오픈소스 기본값: "S + AE이름"

# 컨테이너 이름 (conf.js 의 cnt_arr 와 같아야 함)
CNT_STATE = "drowsiness"   # 상태(awake/drowsy), 시각, 누적 횟수
CNT_EYE   = "eye_score"    # 눈 감김 점수(주기적으로 전송, 리소스 브라우저 모니터링용)
CNT_ACK   = "ack"          # 마인크래프트 → 라즈베리파이 확인 신호

# MediaPipe 모델 파일 (download_model.sh 로 받기)
MODEL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "face_landmarker.task")

# 판단 기준 (실험으로 조정)
BLINK_THRESHOLD = 0.50   # eyeBlink 점수(0~1)가 이 값 이상이면 눈 감김
CLOSED_SEC      = 2.0    # 눈 감김이 이 시간(초) 이상 유지되면 졸음
OPEN_SEC        = 0.5    # 졸음 상태에서 눈 뜬 상태가 이 시간 이상 유지되면 정상 복귀
EYE_SEND_SEC    = 1.0    # eye_score 컨테이너 전송 주기(초)
ACK_POLL_SEC    = 1.0    # ack 컨테이너 조회 주기(초)

# EAR(Eye Aspect Ratio) 계산용 랜드마크 번호 (Soukupova & Cech, 2016 방식) - 보조 지표
LEFT_EYE  = [362, 385, 387, 263, 373, 380]
RIGHT_EYE = [33, 160, 158, 133, 153, 144]


# ===================== 명령줄 옵션 =====================
parser = argparse.ArgumentParser()
parser.add_argument('-f', '--fullscreen', help='전체 화면으로 실행', action='store_true')
parser.add_argument('-fl', '--flip', help='카메라 화면 좌우 반전', action='store_true')
parser.add_argument('-c', '--camera', help='카메라 번호(기본 0)', type=int, default=0)
parser.add_argument('--log', help='logs/ 폴더에 프레임별 CSV 기록(실험용)', action='store_true')
parser.add_argument('--no-tas', help='&Cube 없이 실행(화면 테스트용)', action='store_true')
parser.add_argument('--buzzer', help='GPIO 부저 핀 번호(BCM). 예: --buzzer 18', type=int, default=None)
args = parser.parse_args()


# ===================== &Cube TAS 소켓 통신 =====================
class TasClient:
    """&Cube 의 TAS(3105 포트)에 소켓으로 연결해 컨테이너에 데이터를 보내는 클래스.
    수업 코드의 send_cin() 과 같은 형식({'ctname':..., 'con':...}<EOF>)을 사용합니다."""

    def __init__(self, host, port, enabled=True):
        self.host, self.port, self.enabled = host, port, enabled
        self.sock = None
        self.lock = threading.Lock()
        if enabled:
            self.connect()

    def connect(self):
        try:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.sock.connect((self.host, self.port))
            print(f"[TAS] connected {self.host}:{self.port}")
        except OSError as e:
            self.sock = None
            print(f"[TAS-ERROR] 연결 실패: {e}  (&Cube 가 실행 중인지 확인)")

    def send_cin(self, con, msg):
        """con 이라는 컨테이너에 msg 를 저장하도록 &Cube 에 요청"""
        if not self.enabled:
            print(f"[NO-TAS] {con} <- {msg}")
            return
        cin = {'ctname': con, 'con': msg}
        data = (json.dumps(cin, ensure_ascii=False) + '<EOF>').encode('utf-8')
        with self.lock:
            for _ in range(2):                    # 끊겼으면 한 번 재연결 후 재전송
                if self.sock is None:
                    self.connect()
                if self.sock is None:
                    return
                try:
                    self.sock.sendall(data)
                    print(f"[SEND] {con} <- {msg}")
                    return
                except OSError as e:
                    print(f"[TAS-ERROR] 전송 실패: {e} → 재연결")
                    self.sock = None


# ===================== 졸음 판단 (인지 → 판단) =====================
class DrowsinessJudge:
    """눈 감김 여부를 시간 순서대로 받아 상태(awake/drowsy)를 결정합니다.
    update() 는 상태가 바뀌는 순간에만 'drowsy' 또는 'awake' 를 돌려줍니다."""

    def __init__(self, closed_sec=CLOSED_SEC, open_sec=OPEN_SEC):
        self.closed_sec = closed_sec
        self.open_sec = open_sec
        self.state = "awake"
        self.count = 0             # 누적 졸음 횟수
        self.closed_since = None   # 눈을 감기 시작한 시각
        self.open_since = None     # 졸음 상태에서 눈을 뜨기 시작한 시각

    def update(self, eyes_closed, now):
        # 얼굴이 안 보이면(None) 판단하지 않고 타이머만 초기화
        if eyes_closed is None:
            self.closed_since = None
            self.open_since = None
            return None

        if eyes_closed:
            self.open_since = None
            if self.closed_since is None:
                self.closed_since = now
            if self.state == "awake" and now - self.closed_since >= self.closed_sec:
                self.state = "drowsy"
                self.count += 1
                return "drowsy"
        else:
            self.closed_since = None
            if self.state == "drowsy":
                if self.open_since is None:
                    self.open_since = now
                if now - self.open_since >= self.open_sec:
                    self.state = "awake"
                    self.open_since = None
                    return "awake"
        return None

    def closed_duration(self, now):
        return 0.0 if self.closed_since is None else now - self.closed_since


# ===================== 피드백: 마인크래프트 확인 신호(ack) 조회 =====================
class AckWatcher(threading.Thread):
    """Mobius 의 ack 컨테이너 최신값(/la)을 주기적으로 조회해서,
    새로운 데이터가 생기면 ack_event 를 켭니다. (Section 4 HTTP 실습의 get_la_data 방식)"""

    def __init__(self):
        super().__init__(daemon=True)
        self.url = f"http://{MOBIUS_HOST}:{MOBIUS_PORT}/{CSE_BASE}/{AE_NAME}/{CNT_ACK}/la"
        self.headers = {'Accept': 'application/json', 'X-M2M-RI': 'ri-ack', 'X-M2M-Origin': AE_ID}
        self.ack_event = threading.Event()
        self.last_ri = None
        self.first = True

    def run(self):
        while True:
            try:
                res = requests.get(self.url, headers=self.headers, timeout=3)
                if res.status_code == 200:
                    cin = res.json().get('m2m:cin', {})
                    ri = cin.get('ri')
                    if self.first:            # 프로그램 시작 전에 있던 ack 는 무시
                        self.last_ri = ri
                    elif ri and ri != self.last_ri:
                        self.last_ri = ri
                        print(f"[ACK] 마인크래프트 확인 신호 수신: {cin.get('con')}")
                        self.ack_event.set()
                self.first = False
            except requests.RequestException as e:
                print(f"[ACK-ERROR] {e}")
            time.sleep(ACK_POLL_SEC)


# ===================== 보조 함수 =====================
def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def state_message(event, judge, closed_sec=0.0):
    """drowsiness 컨테이너에 저장할 JSON 문자열"""
    return json.dumps({
        "event": event,               # start / drowsy / awake / ack
        "state": judge.state,         # awake / drowsy
        "count": judge.count,         # 누적 졸음 횟수
        "time": now_str(),            # 발생 시각
        "closed_sec": round(closed_sec, 1),
    }, ensure_ascii=False)


def eye_aspect_ratio(landmarks, idx, w, h):
    """EAR = (|p2-p6| + |p3-p5|) / (2|p1-p4|)  (보조 지표, 화면/CSV 표시용)"""
    p = [(landmarks[i].x * w, landmarks[i].y * h) for i in idx]
    d = lambda a, b: math.dist(a, b)
    horizontal = d(p[0], p[3])
    if horizontal == 0:
        return 0.0
    return (d(p[1], p[5]) + d(p[2], p[4])) / (2.0 * horizontal)


def draw_bar(frame, x, y, label, value, threshold):
    """눈 감김 점수 막대"""
    cv2.putText(frame, f"{label} {value:.2f}", (x, y), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
    cv2.rectangle(frame, (x, y + 6), (x + 150, y + 18), (80, 80, 80), 1)
    color = (0, 0, 255) if value >= threshold else (0, 200, 0)
    cv2.rectangle(frame, (x, y + 6), (x + int(150 * min(value, 1.0)), y + 18), color, -1)
    tx = x + int(150 * threshold)
    cv2.line(frame, (tx, y + 3), (tx, y + 21), (0, 255, 255), 1)


# ===================== 부저(선택) =====================
buzzer = None
if args.buzzer is not None:
    try:
        from gpiozero import Buzzer
        buzzer = Buzzer(args.buzzer)
        print(f"[BUZZER] GPIO {args.buzzer} 사용")
    except Exception as e:
        print(f"[BUZZER-ERROR] {e} → 부저 없이 실행")


# ===================== 모델 로드 =====================
if not os.path.exists(MODEL_PATH):
    raise SystemExit(f"모델 파일이 없습니다: {MODEL_PATH}\n  → bash download_model.sh 로 먼저 받아주세요.")

options = vision.FaceLandmarkerOptions(
    base_options=mp_python.BaseOptions(model_asset_path=MODEL_PATH),
    running_mode=vision.RunningMode.VIDEO,   # 웹캠 영상(프레임마다 timestamp 전달)
    num_faces=1,                             # 한 사람 기준
    output_face_blendshapes=True,            # eyeBlinkLeft / eyeBlinkRight 점수 사용
)
landmarker = vision.FaceLandmarker.create_from_options(options)


# ===================== 준비 =====================
tas = TasClient(TAS_HOST, TAS_PORT, enabled=not args.no_tas)
judge = DrowsinessJudge()
ack_watcher = AckWatcher()
if not args.no_tas:
    ack_watcher.start()

tas.send_cin(CNT_STATE, state_message("start", judge))   # 시작 알림 (마인크래프트 초기화용)

log_writer = None
if args.log:
    os.makedirs("logs", exist_ok=True)
    log_path = os.path.join("logs", datetime.now().strftime("drowsy_%Y%m%d_%H%M%S.csv"))
    log_file = open(log_path, "w", newline="", encoding="utf-8")
    log_writer = csv.writer(log_file)
    log_writer.writerow(["time", "face", "blink_left", "blink_right", "blink_avg", "ear", "closed", "state", "count"])
    print(f"[LOG] {log_path}")

cap = cv2.VideoCapture(args.camera)
cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)

WINDOW = "Drowsiness AIoT"
if args.fullscreen:
    cv2.namedWindow(WINDOW, cv2.WND_PROP_FULLSCREEN)
    cv2.setWindowProperty(WINDOW, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN)

alarm_on = False         # 라즈베리파이 쪽 경고(화면/부저) - 마인크래프트 확인 전까지 유지
last_eye_send = 0.0
last_ts_ms = 0
fps, fps_t, fps_n = 0.0, time.time(), 0

# ===================== 메인 루프: 카메라 → 인지 → 판단 → 실행/전송 =====================
try:
    while True:
        ret, frame = cap.read()
        if not ret:
            print("[CAM-ERROR] 카메라 프레임을 읽지 못했습니다.")
            break
        if args.flip:
            frame = cv2.flip(frame, 1)
        h, w, _ = frame.shape
        now = time.time()

        # --- 1) 인지: MediaPipe Face Landmarker ---
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
        ts_ms = max(int(now * 1000), last_ts_ms + 1)      # VIDEO 모드는 timestamp 가 증가해야 함
        last_ts_ms = ts_ms
        result = landmarker.detect_for_video(mp_image, ts_ms)

        face = bool(result.face_landmarks)
        blink_l = blink_r = blink_avg = ear = 0.0
        eyes_closed = None
        if face:
            scores = {c.category_name: c.score for c in result.face_blendshapes[0]}
            blink_l = scores.get("eyeBlinkLeft", 0.0)
            blink_r = scores.get("eyeBlinkRight", 0.0)
            blink_avg = (blink_l + blink_r) / 2.0
            lm = result.face_landmarks[0]
            ear = (eye_aspect_ratio(lm, LEFT_EYE, w, h) + eye_aspect_ratio(lm, RIGHT_EYE, w, h)) / 2.0
            # 양쪽 눈 모두 기준값 이상일 때만 '눈 감김' (한쪽 윙크는 제외)
            eyes_closed = blink_l >= BLINK_THRESHOLD and blink_r >= BLINK_THRESHOLD

            # 눈 주변 랜드마크 표시
            for i in LEFT_EYE + RIGHT_EYE:
                cv2.circle(frame, (int(lm[i].x * w), int(lm[i].y * h)), 2, (0, 255, 255), -1)

        # --- 2) 판단 ---
        closed_sec = judge.closed_duration(now)
        event = judge.update(eyes_closed, now)

        # --- 3) 실행: 상태가 바뀌면 Mobius 에 저장 ---
        if event == "drowsy":
            alarm_on = True
            tas.send_cin(CNT_STATE, state_message("drowsy", judge, closed_sec))
        elif event == "awake":
            tas.send_cin(CNT_STATE, state_message("awake", judge))

        # 눈 감김 점수 주기 전송 (리소스 브라우저에서 실시간 확인)
        if face and now - last_eye_send >= EYE_SEND_SEC:
            last_eye_send = now
            tas.send_cin(CNT_EYE, f"{blink_avg:.2f}")

        # --- 4) 피드백: 마인크래프트 확인 신호 → 경고 해제 ---
        if ack_watcher.ack_event.is_set():
            ack_watcher.ack_event.clear()
            alarm_on = False
            tas.send_cin(CNT_STATE, state_message("ack", judge))

        # 부저 (경고 중이면 0.5초 간격으로 울림)
        if buzzer is not None:
            if alarm_on and int(now * 2) % 2 == 0:
                buzzer.on()
            else:
                buzzer.off()

        # --- 화면 표시 ---
        fps_n += 1
        if now - fps_t >= 1.0:
            fps, fps_t, fps_n = fps_n / (now - fps_t), now, 0

        cv2.rectangle(frame, (0, 0), (w, 120), (30, 30, 30), -1)
        if face:
            draw_bar(frame, 10, 20, "eyeBlinkL", blink_l, BLINK_THRESHOLD)
            draw_bar(frame, 10, 55, "eyeBlinkR", blink_r, BLINK_THRESHOLD)
            cv2.putText(frame, f"EAR {ear:.3f}", (10, 105), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
        else:
            cv2.putText(frame, "NO FACE", (10, 45), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 165, 255), 2, cv2.LINE_AA)

        state_color = (0, 0, 255) if judge.state == "drowsy" else (0, 200, 0)
        cv2.putText(frame, judge.state.upper(), (220, 45), cv2.FONT_HERSHEY_SIMPLEX, 1.2, state_color, 3, cv2.LINE_AA)
        cv2.putText(frame, f"closed {judge.closed_duration(now):.1f}s / {CLOSED_SEC:.1f}s", (220, 80),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
        cv2.putText(frame, f"count {judge.count}   fps {fps:.1f}", (220, 105),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)

        if alarm_on and int(now * 2) % 2 == 0:   # 경고 중이면 빨간 테두리 깜빡임
            cv2.rectangle(frame, (0, 0), (w - 1, h - 1), (0, 0, 255), 12)
            cv2.putText(frame, "DROWSY! Confirm in Minecraft", (20, h - 25),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 255), 2, cv2.LINE_AA)

        if log_writer is not None:
            log_writer.writerow([f"{now:.3f}", int(face), f"{blink_l:.3f}", f"{blink_r:.3f}", f"{blink_avg:.3f}",
                                 f"{ear:.4f}", "" if eyes_closed is None else int(eyes_closed), judge.state, judge.count])

        cv2.imshow(WINDOW, frame)
        key = cv2.waitKey(1) & 0xFF
        if key == ord('q'):        # q: 종료
            break
        if key == ord('a'):        # a: (테스트용) 키보드로 경고 해제
            ack_watcher.ack_event.set()

except KeyboardInterrupt:
    pass

# ===================== 정리 =====================
cap.release()
cv2.destroyAllWindows()
landmarker.close()
if buzzer is not None:
    buzzer.off()
if log_writer is not None:
    log_file.close()
print("[END] 졸음 감지 종료")
