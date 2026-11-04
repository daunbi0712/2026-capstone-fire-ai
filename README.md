# CCTV AI 화재 감지 MVP

React + Vite / FastAPI / SQLite. **연기 YOLO 세그멘테이션 및 음향 Whisper 모델 연동.**

## 실행 방법 (Python 3.10+, Node.js 18+)

터미널 1:
```bash
cd backend
python -m venv .venv
source .venv/bin/activate
# Windows: .venv\Scripts\activate
pip install -r requirements-smoke.txt
uvicorn main:app --reload
```

터미널 2:
```bash
cd frontend
npm install
npm run dev
```

브라우저에서 http://localhost:5173 / API 명세 http://localhost:8000/docs

## 기능

1. MP4/WebM/Ogg 영상 업로드(100MB 이하), 재생. 영상 아래 좌표 작업판에서 **수동으로** 불꽃 박스/연기 다각형 등록·삭제. 재생 시각 및 정규화 좌표 SQLite 저장. 업로드 후 연기 AI 자동 분석 및 영상 위 연기 영역 표시. 불꽃 자동 탐지는 미구현. 작업판은 영상과 별도로 배치(실제 영상 위 추적 오버레이는 추후 구현).
2. 위험 단어 추가·삭제·위험도 수정. 입력 문장의 단순 부분 문자열 매칭, 음향 종류와 문장 및 매칭 결과 DB 저장. 실제 STT/음향 분류는 미구현.
3. 불꽃·연기·음향 결과를 한 레코드로 저장하고 조회. **경보 단계 결정/알림 기능은 선택된 MVP 범위에 없음.**

## DB

`backend/data/app.db` 자동 생성. `videos`, `annotations`, `keywords`, `audio_logs`, `detections` 테이블. 업로드 영상은 `backend/data/videos`에 저장. 백업 없이 삭제하면 데이터 복구 불가.

## AI 모델 연동을 위한 API 예시

POST `/api/detections`:
```json
{"camera_id":"CCTV-001","fire":{"detected":true,"confidence":0.91},"smoke":{"detected":false,"confidence":0.23},"audio":{"detected":true,"keyword":"불이야"}}
```

POST `/api/videos/{video_id}/annotations`:
```json
{"kind":"fire","time_seconds":2.5,"shape":{"box":{"x":0.2,"y":0.3,"width":0.1,"height":0.15}},"confidence":0.92}
```

연기 영역은 `kind:"smoke"`와 `shape:{"polygon":[{"x":0.1,"y":0.2},{"x":0.4,"y":0.2},{"x":0.3,"y":0.5}]}` 형식. 좌표는 0~1 정규화.

## 주의사항

로컬 개발용 MVP. 인증·권한 관리, 동시 접속, CCTV 스트리밍, 불꽃 자동 추론, 데이터 보존/삭제 정책은 미구현. 실제 CCTV 영상/음성 개인정보를 입력하기 전 보안과 접근 제어를 추가해야 합니다.

## 음향 AI 모델 연동 (추가)

원본 `음향화재탐지코드(1).txt`의 구문 오류를 수정하고, **Whisper STT를 FastAPI 서버에서 실행**하도록 분리했습니다. 원본의 `superb/wav2vec2-base-superb-ks`는 환경음 탐지용이 아닌 음성 명령 분류 모델이므로 교체했습니다.

1. 백엔드 가상환경에서 `pip install -r requirements-audio.txt`를 실행합니다. 첫 음향 분석 요청 때 `faster-whisper`가 `tiny` 모델을 내려받습니다(인터넷 필요). 모델이 이미 캐시되어 있으면 재사용합니다. Python 3.10~3.12 권장.
2. `uvicorn main:app --reload`로 서버를 실행합니다. 프론트엔드에서 **위험 단어를 먼저 등록**한 뒤, 음성 파일을 업로드하거나 마이크 녹음을 시작합니다.
3. 브라우저가 오디오를 16kHz 16-bit PCM WAV로 변환하여 `/api/audio/analyze`에 전송합니다. 서버는 Whisper로 문장을 인식하고, 등록된 단어와 매칭해 `audio_logs` 및 `detections`에 자동 저장합니다.
4. `GET /api/audio/model-status`에서 로딩 여부를 확인합니다. 첫 요청은 모델 다운로드와 로딩으로 오래 걸릴 수 있습니다. 브라우저 마이크는 localhost 또는 HTTPS에서 사용하세요.

### 환경음(비명·경보음) 분류 선택 기능

`pip install transformers torch` 후 백엔드 시작 전 `FIRE_SOUND_CLASSIFIER=1` 환경변수를 설정하면 AudioSet 기반 `MIT/ast-finetuned-audioset-10-10-0.4593` 분류기를 함께 실행합니다. 이 모델은 별도 다운로드가 필요하고 CPU에서는 느릴 수 있습니다. 분류 성능/임계값(0.3)은 검증 전 데모 기준입니다. **기본값은 꺼짐**이며 Whisper 위험 단어 탐지는 기본으로 동작합니다.

### 제한사항

- 오디오 파일 최대 30초, WAV 변환 후 8MB 이하. 분석은 녹음 종료 후 실행하는 **클립 기반** 방식이며 원본의 무한 반복 실시간 마이크 감지는 아닙니다.
- 모델 파일은 ZIP에 포함하지 않습니다. 첫 실행 시 다운로드가 필요합니다.
- 음성 인식 오탐 가능성이 있으며 실제 화재 신고/경보 자동 발령에 사용하면 안 됩니다.
- 프론트엔드는 브라우저 오디오 디코딩이 가능한 형식만 지원합니다. 일부 브라우저에서 MP3 등 형식 지원이 다릅니다.
- 개인정보 보호를 위해 실제 사람의 음성을 녹음하기 전 동의와 접근 제어, 보존 정책이 필요합니다.

## 연기 AI 모델

제공된 `smoke_infer.py`의 마스크 합집합 면적 계산을 서버에 적용했습니다. 함께 제공된 `best.pt`는 `backend/models/smoke.pt`에 포함했습니다. 다른 가중치는 `FIRE_SMOKE_WEIGHTS`로 지정합니다.

- 백엔드 가상환경에서 `pip install -r requirements-smoke.txt` 설치 후 서버를 재시작하세요.
- 화면에서 영상 업로드 시 자동 분석하며 기존 영상은 **연기 다시 분석**을 누릅니다. CPU에서 약 초당 2프레임을 샘플링합니다. 최대 1800개 샘플(약 15분)을 초과하면 짧은 영상으로 나눠야 합니다.
- 신뢰도 0.25 이상인 `yan`/`smoke` 마스크를 합쳐 화면의 1% 이상이면 연기 감지로 기록합니다. 샘플 사이의 짧은 연기는 놓칠 수 있으며 임계값은 원본 기본값으로, 정확도 검증이 필요합니다. 경보 발령은 하지 않습니다.
- 주황색 연기 영역, 최대 면적, 첫 감지 시각을 표시합니다. 감지 시각 버튼으로 해당 장면을 확인할 수 있습니다.
- `POST /api/videos/{id}/smoke`로 분석하고 `GET /api/videos/{id}/smoke`로 저장 결과를 조회합니다. `GET /api/smoke/model-status`는 가중치 존재/로드 여부를 반환합니다.
- 결과는 `smoke_results`에 영상별로 저장하고 요약은 `detections`에 추가합니다. 수동 영역은 유지됩니다. 실패 시 업로드 영상은 남아 재분석할 수 있습니다.
