# LearningX 강의 녹취·요약 (동서대학교 기말고사 복습용)

`https://canvas.dongseo.ac.kr` 의 수강 과목에서 주차별 강의 영상 목록을 자동으로 찾아
**자막 → (없으면) 음성 추출 + Whisper 변환 → Claude 요약** 을 과목/주차별 폴더에 저장합니다.

## 동작 방식 (출석·진도·제한 관련)

| 항목 | 처리 |
|---|---|
| 로그인 | 처음 한 번 브라우저 창에서 **직접** 로그인. 쿠키만 `data/cookies.json` 에 저장(비밀번호 저장 안 함) |
| 강의 목록 | LearningX "강의콘텐츠" 탭을 백그라운드로 열어, 그 페이지가 스스로 불러오는 목록 API 응답을 사용 + Canvas 모듈 이름으로 주차 판단 |
| 출석/진도 | **동영상 플레이어를 열거나 재생하지 않습니다.** 콘텐츠 정보(content.php)와 영상 파일에서 음성만 읽으므로 진도/출석 기록 API를 호출하지 않습니다. Canvas 모듈의 파일은 완료 조건이 아직 미충족이면 열람 기록이 생길 수 있어 건너뜁니다 |
| 자막 | 콘텐츠에 자막(VTT/SRT/SMI) 또는 Canvas 미디어 자막이 있으면 우선 사용(Whisper 생략) |
| 녹음 | 자막이 없으면 영상 대신 **음성만** 16kHz 모노로 추출 → 로컬 Whisper. 재생 버튼 조작 불필요 |
| 제한 | HTTP 401/403, HTML 로그인 페이지 반환, DRM/암호화 스트림(HLS 키) 감지 시 **우회하지 않고 건너뛰고** `output/<과목>/_접근제한_보고.txt` 에 기록 + 화면에 표시 |

## 설치 (Windows)

1. [Python 3.10+](https://www.python.org/downloads/) 설치 (설치 시 "Add python.exe to PATH" 체크)
2. 이 폴더에서 `setup.bat` 더블클릭
3. Claude API 키: 콘솔 로그인 `ant auth login`, 또는 환경변수 `ANTHROPIC_API_KEY` 설정
   (요약 없이 녹취록만 만들 땐 필요 없음: `--no-summary`)

Edge/Chrome 이 설치돼 있으면 그대로 사용하므로 추가 브라우저 다운로드가 없습니다.
macOS/Linux 는 `./setup.sh`, `./run.sh`.

## 사용 순서

```
run.bat login          ← 브라우저가 뜨면 직접 로그인 후, 검은 창에서 Enter
run.bat lectures       ← 과목 선택 → 주차별 강의 영상 목록 확인
run.bat test           ← 강의 1개만 처리 (짧은 강의 추천) → 결과 파일 확인
run.bat run            ← 과목 선택 → 처리할 강의 선택(all / 1-5 / 2,4,7) → 일괄 처리
run.bat exam           ← 과목 전체 기말 총정리(주차 요약본만 입력, API 1회)
```

`run` 은 `test` 가 한 번 성공해야 실행됩니다(`--force` 로 무시 가능).
중간에 꺼도 다시 실행하면 이미 만든 녹취록/요약은 건너뜁니다(API 재호출 없음).
비대화식: `run.bat run --course 1 --select all`

## 결과 폴더

```
output/
  자료구조/
    01주차/
      1주차 강의 서론.녹취록.txt   ← [mm:ss] 타임스탬프 포함 전체 녹취
      1주차 강의 서론.요약.md      ← 요약 6개 항목 + 시험 키워드 원문 부록
    02주차/ ...
    00_기말고사_총정리.md
    _접근제한_보고.txt
```

요약본 구성: ① 강의 전체 내용 ② 시험 출제 직접 언급(시점 포함) ③ 반복 강조 개념 ④ 교재 페이지·시험 범위
⑤ 구체적 사례 ⑥ 예상 객관식 5·단답형 5·서술형 3 (정답/해설).

## 저사양·저비용 설정 (`config.json`)

| 키 | 기본값 | 설명 |
|---|---|---|
| `whisper_model` | `small` | 느리면 `base`(빠름, 정확도↓). RAM 4GB 이하면 `base` 권장 |
| `whisper_threads` | 0(자동) | CPU 코어-1 사용. PC가 버벅이면 2로 |
| `claude_model` | `claude-opus-5-5` | 품질 우선 기본값. 비용을 크게 줄이려면 `claude-sonnet-5-5`(약 1/2) 또는 `claude-haiku-5-5`(약 1/40) |
| `claude_effort` | `medium` | `low` 로 낮추면 출력 토큰 절감 |
| `use_batch_api` | `false` | `true` 면 Batch API 로 일괄 제출(**비용 50%**, 결과까지 보통 1시간 이내·최대 24시간) |
| `summarize` | `true` | `false` 면 녹취록만 |
| `keep_audio` | `false` | 추출한 음성 파일 보관 여부 |
| `browser_path` | (없음) | 브라우저 실행 파일 경로를 직접 지정할 때 |

API 사용량을 줄이는 장치: 강의당 호출 1회, 로컬에서 군말·반복 문장 제거 + 1분 단위 문단화 후 전송,
시험 키워드 문장은 로컬에서 무료 추출, 이미 요약된 강의는 재호출 안 함, 총정리는 녹취록이 아닌 요약본만 사용.
누적 토큰은 `data/usage.json` 에 기록됩니다.

참고: 75분 강의 기준 Whisper `small` 은 저사양 CPU에서 30~60분 정도 걸릴 수 있습니다(자막 있는 강의는 수 초).

## 문제 해결

- **강의 목록이 비어 있음 / 영상 주소를 못 찾음**: `run.bat probe` → `debug/` 폴더에 원본 구조가 저장됩니다.
  (학번 등 개인정보가 들어 있을 수 있으니 공유 전 확인) 이 파일을 보면 파서를 맞출 수 있습니다.
- **인증 실패/세션 만료**: `run.bat login` 다시 실행.
- **LearningX 토큰 만료**: `run.bat lectures --refresh`.
