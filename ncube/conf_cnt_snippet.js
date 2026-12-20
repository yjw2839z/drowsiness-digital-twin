// ===================================================================
// &Cube(nCube-Thyme) conf.js 의 "// build cnt" 부분에 붙여넣기
// (기존 facial_recognition 컨테이너 3줄은 주석 처리하거나 지워도 됩니다)
// ===================================================================

/* 졸음 상태 컨테이너: {"event","state","count","time","closed_sec"} JSON 저장 */
cnt_arr[count] = {};
cnt_arr[count].parent = '/' + cse.name + '/' + ae.name;
cnt_arr[count++].name = 'drowsiness';

/* 눈 감김 점수 컨테이너: 1초마다 0.00~1.00 값 저장 (리소스 브라우저 실시간 확인용) */
cnt_arr[count] = {};
cnt_arr[count].parent = '/' + cse.name + '/' + ae.name;
cnt_arr[count++].name = 'eye_score';

/* 확인 신호 컨테이너: 마인크래프트에서 '확인 블록'을 누르면 데이터가 생김 (가상 → 현실 피드백) */
cnt_arr[count] = {};
cnt_arr[count].parent = '/' + cse.name + '/' + ae.name;
cnt_arr[count++].name = 'ack';
