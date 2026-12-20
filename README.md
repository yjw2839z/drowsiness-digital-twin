# 눈 깜빡임 인식 기반 졸음 감지 디지털 트윈 알림 시스템

한신대학교 자율지능IoT시스템 기말 프로젝트

MediaPipe Face Landmarker로 눈 감김을 인식하는 **AIoT 디바이스(Raspberry Pi 5)**, oneM2M **IoT 서버(Mobius)**, **리소스 브라우저**, **Minecraft 디지털 트윈**이 서로 데이터를 주고받으며 동작합니다.

```
[현실]                                 [IoT 플랫폼]                         [가상]
Raspberry Pi 5 + 웹캠                   Mobius (oneM2M)                      Minecraft (Spigot + RaspberryJuice)
 ① 인지: Face Landmarker                                                     
    eyeBlinkLeft/Right 점수  ──&Cube──▶  drowsiness  ──MQTT 알림──▶  ③ 상태 블록(초록/빨강), 경고등,
 ② 판단: 양쪽 눈 감김 2초 유지          eye_score                          채팅 경고, 누적 횟수 탑
    → drowsy / 다시 뜨면 awake                                                  
 ⑤ 피드백: 화면 경고·부저 해제  ◀──HTTP 조회──  ack  ◀──HTTP 생성──  ④ 확인 블록(금 블록) 우클릭
                                           ▲
                                    리소스 브라우저 (실시간 모니터링)
```

- 현실 → 가상: 졸음 상태가 Minecraft 책상 위 블록으로 표현됩니다.
- 가상 → 현실: Minecraft에서 확인 블록을 누르면 라즈베리파이의 경고가 해제됩니다. 그 결과(`event: ack`)가 다시 Mobius에 저장되면 Minecraft 경고등이 꺼지면서 한 번의 순환(인지 → 판단 → 실행 → 피드백)이 끝납니다.

## 폴더 구성

| 경로 | 설명 | 실행 위치 |
|---|---|---|
| `raspberrypi/drowsiness_detection.py` | 졸음 감지 AIoT 디바이스 (facial_recognition.py 수정) | Raspberry Pi 5 |
| `raspberrypi/download_model.sh` | MediaPipe `face_landmarker.task` 모델 다운로드 | Raspberry Pi 5 |
| `ncube/conf_cnt_snippet.js` | &Cube `conf.js`에 넣을 컨테이너 3개 | Raspberry Pi 5 (&Cube) |
| `minecraft/drowsiness_twin_minecraft.py` | Minecraft 디지털 트윈 (Section 5 코드 수정) | PC |

## Mobius 리소스 구조

```
/Mobius/AIDLab-Test
 ├─ drowsiness   상태 기록 (라즈베리파이 → Mobius)
 ├─ eye_score    눈 감김 점수 0.00~1.00, 1초 간격 (라즈베리파이 → Mobius)
 └─ ack          확인 신호 (Minecraft → Mobius)
```

`drowsiness` 컨테이너의 `con` 값 예시:

```json
{"event": "drowsy", "state": "drowsy", "count": 3, "time": "2026-12-20 18:30:00", "closed_sec": 2.0}
```

| event | 언제 생기나 | Minecraft 반응 |
|---|---|---|
| `start` | 라즈베리파이 프로그램 시작 | 상태 블록 초록, 경고등 끔 |
| `drowsy` | 양쪽 눈 감김이 2초 이상 유지 | 상태 블록 빨강, 경고등 켬, 채팅 경고, 탑 높이 = 누적 횟수 |
| `awake` | 졸음 후 눈을 0.5초 이상 뜸 | 상태 블록 초록 |
| `ack` | Minecraft 확인 신호를 라즈베리파이가 받음 | 경고등 끔, "확인 완료" 채팅 |

## 1. Raspberry Pi 5 (AIoT 디바이스)

```bash
cd ~/Downloads/drowsiness-digital-twin/raspberrypi
/usr/local/bin/python3.11 -m venv env_drowsy      # 수업에서 만든 Python 3.11 사용
source env_drowsy/bin/activate
pip install -r requirements.txt
bash download_model.sh                              # face_landmarker.task 받기
```

`drowsiness_detection.py` 윗부분에서 `MOBIUS_HOST`와 `AE_NAME`을 내 환경에 맞게 수정합니다.

## 2. &Cube (nCube-Thyme)

`conf.js`의 `// build cnt` 부분에 `ncube/conf_cnt_snippet.js` 내용을 붙여 넣고 저장한 뒤 실행합니다.

```bash
cd ~/(나의 프로젝트 폴더)/nCube-Thyme-Nodejs-2.3.3
node thyme.js          # "TAS 3105 listening" 확인
```

## 3. PC (Minecraft)

1. Spigot 서버 실행: `java -Xms1G -Xmx8G -jar spigot-1.21.8.jar` (plugins 폴더에 `raspberryjuice-1.12.1.jar`)
2. Minecraft 1.21.8로 `localhost`에 접속하고, 크리에이티브 모드에서 **검**을 들어 둡니다.
3. 실행:
   ```bash
   pip install -r minecraft/requirements.txt
   python minecraft/drowsiness_twin_minecraft.py
   ```
   `MOBIUS_HOST`와 `AE_NAME`은 라즈베리파이 쪽과 같게 맞춥니다. 실행하면 플레이어 앞에 책상이 생깁니다.

| 블록 | 위치 | 의미 |
|---|---|---|
| 참나무 판자 3칸 | 책상 | — |
| 금 블록 | 책상 왼쪽 위 | **확인 버튼** (검으로 우클릭, 또는 채팅 `확인`) |
| 양털 | 책상 가운데 위 | 회색: 대기, 초록: 정상, 빨강: 졸음 |
| 발광석 | 상태 블록 위 | 경고 중(확인 전) |
| 빨강 양털 탑 | 책상 오른쪽 | 누적 졸음 횟수 (최대 20) |

채팅에 `상태`를 입력하면 현재 상태와 누적 횟수를 보여 줍니다.

## 4. 실행 순서 (데모)

1. PC: Mobius 서버 실행
2. Raspberry Pi: `node thyme.js` (&Cube)
3. PC: Spigot 서버 실행 → Minecraft 접속
4. PC: `python minecraft/drowsiness_twin_minecraft.py`
5. Raspberry Pi: `python raspberrypi/drowsiness_detection.py -fl`
6. PC: 리소스 브라우저 실행 → `drowsiness`, `eye_score`, `ack` 컨테이너 확인

데모 영상에는 다음 화면이 동시에 보이도록 녹화합니다.
**라즈베리파이 카메라 창 + Mobius 로그 + 리소스 브라우저 + Minecraft 게임 화면**
(눈 2초 감기 → 빨강/경고등/채팅/탑 → 금 블록 우클릭 → 라즈베리파이 경고 해제 → 경고등 꺼짐)

## 판단 기준 조정

`drowsiness_detection.py` 윗부분의 값을 바꿔 조정합니다.

| 변수 | 기본값 | 설명 |
|---|---|---|
| `BLINK_THRESHOLD` | 0.50 | 양쪽 eyeBlink 점수가 모두 이 값 이상이면 눈 감김 |
| `CLOSED_SEC` | 2.0 | 눈 감김이 이 시간 이상 유지되면 졸음 |
| `OPEN_SEC` | 0.5 | 졸음 후 이 시간 이상 눈을 뜨면 정상 복귀 |

`--log` 옵션으로 실행하면 `logs/`에 프레임별 점수(eyeBlink, EAR, 판정)가 CSV로 저장되어 기준값을 정하는 실험에 쓸 수 있습니다.

## 수업 코드 대비 변경점

| 수업 코드 | 이 프로젝트 |
|---|---|
| Haar Cascade + CNN(`my_model.h5`) 7가지 표정 분류 | MediaPipe Face Landmarker 블렌드셰이프 `eyeBlinkLeft/Right` + EAR 보조 지표 |
| 예측할 때마다 결과 전송 | 2초 유지 조건으로 판단, 상태가 바뀔 때만 전송 (+ 누적 횟수, 시각) |
| `facial_recognition` 컨테이너 1개 | `drowsiness` / `eye_score` / `ack` 컨테이너 3개 |
| 감정별 블록을 플레이어 머리 위에 배치 | 책상 트윈: 상태 블록·경고등·누적 횟수 탑 |
| 현실 → 가상 한 방향 (디지털 섀도) | 확인 블록 → ack → 라즈베리파이 경고 해제 (양방향 디지털 트윈) |
| `mqtt.Client(client_id=...)` (paho-mqtt 2.x 오류) | `CallbackAPIVersion.VERSION2` 사용, 1.x도 호환 |

## 참고

- Google AI Edge, MediaPipe Face Landmarker — https://ai.google.dev/edge/mediapipe/solutions/vision/face_landmarker
- T. Soukupová, J. Čech, "Real-Time Eye Blink Detection using Facial Landmarks," CVWW 2016
- IoTKETI Mobius — https://github.com/IoTKETI/Mobius
- IoTKETI nCube-Thyme-Nodejs — https://github.com/IoTKETI/nCube-Thyme-Nodejs
- RaspberryJuice — https://github.com/zhuowei/RaspberryJuice
