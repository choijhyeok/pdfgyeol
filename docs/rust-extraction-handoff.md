# Rust 추출·레이아웃 인계

다음 제품 작업의 검증 기준은 **#27의 `ed0ccb3bbcff053e55c74e057ebaee26b606fb03`**이다. 이 문서를 담은 분기는 그 커밋 위에 있다. 제품 변경을 시작할 때는 인계 문서 분기에서 이어서 커밋하지 말고 고정된 기준에서 새 작업 분기를 만든다.

| 역할 | 원격 분기 | 검증 커밋 |
| --- | --- | --- |
| 인계 문서 | `choijhyeok/docs/rust-extraction-handoff` | 인계 Draft PR의 head |
| 레이아웃 통합 [#27](https://github.com/choijhyeok/pdfgyeol/pull/27) | `choijhyeok/perf/rust-layout-integration` | `ed0ccb3bbcff053e55c74e057ebaee26b606fb03` |
| #27의 base [#16](https://github.com/choijhyeok/pdfgyeol/pull/16) | `choijhyeok/perf/rust-glyph-evidence` | `55d7d314e0c2df13e29af6524387804b8a4696ad` |
| 과거 제품 비교 기준 | `main` | `7bc3f4f70ada61317de815794c41f04a34e5b3b1` |

인계 시점의 #27은 리뷰 가능한 열린 PR이며 #16 위에 쌓여 있다. #16의 base는 `choijhyeok/perf/rust-numeric-dispatch`다. 표의 `main`은 이전 측정 기준점이다. 통합 또는 배포 전에는 PR 계보와 당시 최신 head를 다시 확인하고 승인된 병합·배포 절차를 따른다.

## 다른 컴퓨터에서 시작

새 clone은 첫 두 줄을 실행한다. 기존 clone에서는 저장소 루트에서 세 번째 줄부터 실행한다.

```sh
git clone https://github.com/choijhyeok/pdfgyeol.git
cd pdfgyeol
git fetch origin
git switch --detach origin/choijhyeok/docs/rust-extraction-handoff
git show HEAD:docs/rust-extraction-handoff.md
```

제품 후속 개발은 별도 분기에서 시작한다. 예시 분기 이름이 이미 있으면 새 이름을 사용한다.

```sh
git switch -c perf/rust-extraction-next ed0ccb3bbcff053e55c74e057ebaee26b606fb03
```

### 설치와 빠른 확인

일반 CPython 3.11 이상과 Rust/Cargo를 준비한다. 한 환경에서 비교할 경우 패키지 버전과 Rust 도구 체인을 맞춘다. 아래는 macOS/Linux의 저장소 루트 기준이다.

```sh
python3 -m venv .venv
. .venv/bin/activate
PDFGYEOL_BUILD_RUST=1 python -m pip wheel --no-deps --wheel-dir dist-handoff .
python -m pip install dist-handoff/pdfgyeol-*-cp311-abi3-*.whl pytest reportlab
python -m pip check
python -c 'import pdfgyeol._native as native; print(native.__file__)'
python examples/make_riverside_notes.py riverside-notes.pdf
pdfgyeol riverside-notes.pdf
python tools/smoke_extraction.py riverside-notes.pdf
python -m pytest -q tests/test_native_extraction.py tests/test_native_glyph_assembly.py tests/test_native_vectors.py
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
```

순수 Python 확인은 별도 venv에서 `PDFGYEOL_BUILD_RUST=0 python -m pip install '.[test]'` 후 `python -m pytest -q tests`를 실행한다. 배포본 API·CLI 설치 대조는 로컬 wheelhouse를 사용하는 [배포본 smoke 절차](api-cli.md#검증)를 따른다. 이 인계의 CLI 재현에는 `--decision`을 넣지 않는다. Decision은 로컬 테스트 제공자로만 확인한다.

## 검증된 제품 경로

- #16까지의 현재 원문 경로는 지원하는 입력에서 Rust 콘텐츠 처리·연산자 dispatch, 수평 글리프 수치 계획, 글리프·직선 원문 레코드 조립을 사용한다. 실제 pdfminer 장치, LTChar, 공개 원문 모델의 생성 순서는 유지한다. [원문 추출](extraction.md) · [추출 연결 코드](../src/pdfgyeol/extraction.py)
- #27에서 공개 `parse_pdf`와 CLI는 적격 페이지에서 Rust 줄 그룹, 라벨·이웃 선택, 셀 귀속, gutter 탐색을 사용한다. 의존 함수나 모델 계약을 확인할 수 없는 경우 기존 Python 경로를 사용한다. 최신 보정에서 CPython 3.14의 stock median을 수락하고, 교체한 median/floor 및 조회 관찰기의 원래 호출·예외를 검증했다. 보험 주석, Decision 선택·검증, 공개 JSON·파일 출력은 기존 경로를 사용한다. [레이아웃 연결 코드](../src/pdfgyeol/_native_layout.py) · [API 연결 코드](../src/pdfgyeol/api.py)
- 고정 10문서 1,374쪽에서 원문 2,528,858개 및 ID 지문을 대조했다. CPython 3.12와 3.14 각각 기본·보험·오프라인 Decision 세 모드의 전체 JSON 길이·SHA 30건, 보험 gold와 오프라인 요청·결과 45건이 #16의 고정 결과와 일치했다. 3.14에서 1,374쪽 모두 native 준비가 수락됐다. 3.12·3.14에서 CLI 출력 바이트와 커널 호출을 확인했다.
- [빌드 전용 CI 46366257928](https://github.com/choijhyeok/pdfgyeol/actions/runs/46366257928)은 `ed0ccb3`에서 성공했다. Linux x86_64/aarch64 CPython 3.11 설치 wheel, macOS arm64 3.12/3.13/3.14 및 x86_64 3.12에서 각각 pytest 289개 통과. 순수 Python 3.12/3.14는 각각 221개 통과·51개 건너뜀이었다. 전체 고정 문서 대조는 macOS arm64에서 수행했으며 설치 테스트 범위와 구분한다.

### 실측과 한계

아래 표는 **이전 통합 후보 `6a1801b`**의 macOS arm64 CPython 3.12 독립 측정이다. 같은 쌍의 공개 파싱+compact JSON CPU 변화 범위다. 음수는 감소다.

| 입력 | #16 대비 | 같은 휠 레이아웃 끔 대비 | 당시 main 대비 |
| --- | ---: | ---: | ---: |
| 48쪽 | −10.81%~−4.87% | −7.31%~−5.07% | −36.59%~−33.05% |
| 15쪽 Form | −6.33%~+0.96% | −5.16%~+1.25% | −20.11%~−10.82% |
| 268쪽 | −7.54%~−0.37% | −5.53%~−3.77% | −46.67%~−39.75% |
| 1,057쪽 | −10.69%~−7.35% | −8.62%~−6.99% | −45.30%~−40.44% |

main 대비 수치에는 #16까지의 추출 개선도 포함된다. 대형 입력의 #16 대비 출력 포함 누적 peak RSS 차이는 −633~+1,090 MiB였다.

**최신 `ed0ccb3`의 3.14.6 측정**은 이미 열린 #27의 직전 `c63a3edf5c53951ac02e9b45420d39b5c16b348c`와 비교했다. 1,057쪽 최초·반복 네 쌍에서 공개 파싱+compact CPU는 34.39~36.79초에서 31.61~33.60초로 줄었다. 쌍별 CPU 감소는 7.75~11.45%, wall 감소는 8.24~11.13%였다. 출력 포함 누적 RSS 차이는 +1,173/+1,173/+168/−399 MiB로 방향이 섞였다. 같은 파싱 객체의 반복 직렬화에서도 macOS 메모리 압축에 따라 현재 RSS가 크게 변했다. 대형 compact 출력과 UTF-8 파일 쓰기는 여전히 메모리 부담이 크다. 이 측정은 Linux 3.14의 성능, 모든 문서의 RSS 상한, 작은 Form의 안정적인 절감을 예측하지 않는다.

## 실험 보존과 다음 작업

- TextFragment 9필드 Rust 초기화 `9f98dce5089a8788d6f428601278dcb581323eac`는 로컬 실험으로 보존했다. 전체 속도 개선이 재현되지 않았고 CPython 3.14에서 모델 바인딩 교체 후 처음 읽는 지연 타입 주석이 달라졌다. 다음 제품 기준에는 포함하지 않는다.
- 좁은 CID/토큰 실험은 문서 지원률, 공유 글꼴과 fallback 상태, 중복 토큰 실행 비용이 남았다. 보험의 줄 조립·inset 기하 실험은 전체 보험 속도 개선을 입증하지 못했다. 별도 JSON writer는 생성자·인코더·감사 순서의 공개 계약 차이가 있었다. 이들 실험은 제품 기준에서 분리돼 있다.

### 수평 show 체크포인트

체크포인트 [`4c9725948146657f24627288a3a687deb879b2b4`](https://github.com/choijhyeok/pdfgyeol/commit/4c9725948146657f24627288a3a687deb879b2b4)는 **미채택 실험**이다. 정상 CPython 수평 경로에서 기하 항목의 개수 상한이 8 이상인 수치 계획을 평탄한 리스트에 저장한다. 기존 Python 루프는 글자 단위 반복자를 소비해 실제 LTChar를 만들고 기존 장치에 한 번 넘긴다. 짧은 경로·하위 장치·교체된 커널은 기존 표현을 사용한다. 폰트 계획, 캐시, 생성자, 필드·색·태그 접근, Form, 원문 모델은 기존 경로에 있다.

```sh
git fetch origin refs/heads/choijhyeok/perf/horizontal-show-plan
git switch --detach 4c9725948146657f24627288a3a687deb879b2b4
# 위의 설치 절차를 새 가상 환경과 새 wheel 디렉터리에서 실행
python -m pytest -q tests/test_native_extraction.py -k 'compact or horizontal or identity'
```

48쪽의 82,150자 중 19,618자(일반 14,339·Identity 5,279), 15쪽 Form의 33,460자 중 30,979자가 새 표현을 소비했다. 수락 show마다 실제 LTChar 목록을 한 번 전달했고, 원문과 ID, 기본 compact JSON 길이·SHA, 관찰한 감사 사건 수가 같았다. macOS arm64 설치 wheel에서 CPython 3.12·3.14 pytest 각 292개 통과, 순수 3.12는 221개 통과·54개 건너뜀이다. 3.14의 `TextFragment` 서명과 지연 타입 주석은 기준과 일치했다.

| 입력 | 같은 휠 켬/끔 raw CPU | 같은 휠 켬/끔 파싱+compact CPU | #27 대비 파싱+compact CPU |
| --- | ---: | ---: | ---: |
| 48쪽 | −7.54%~+5.72% | −3.79%~+6.24% | −1.19%~+3.84% |
| 15쪽 Form | −0.60%~+0.37% | −1.24%~+1.52% | −0.99%~+0.73% |

이 실험에서 전체 개선은 반복되지 않았고 48쪽에서 느려진 쌍도 있었다. 제품 기준은 `ed0ccb3`으로 유지한다. 대형 입력, 전체 1,374쪽, Linux, 빌드 전용 CI는 이 실험에서 실행하지 않았다. [실험 분기](https://github.com/choijhyeok/pdfgyeol/tree/choijhyeok/perf/horizontal-show-plan)

### 공개 가능한 재현 입력

다음 합성 입력은 48쪽 수평 본문과 15쪽 중첩 Form의 실행 경로를 확인하는 데 쓴다. 기존 동결 입력의 수치나 글꼴 구성을 재현하지 않는다. Identity-H, 캐시 hit/miss, 수직 폴백은 [저장소의 native 추출 테스트](../tests/test_native_extraction.py)를 사용한다. 공유 가능한 자체 PDF를 쓰려면 아래 명령의 경로만 바꾼다.

```sh
python - <<'PY'
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen.canvas import Canvas

body = Canvas("horizontal-48.pdf", pagesize=letter, invariant=1)
for page in range(48):
    for row in range(48):
        body.drawString(36, 760 - 14 * row, f"Horizontal sample {page:02d}/{row:02d} 0123456789")
    body.showPage()
body.save()

forms = Canvas("nested-form-15.pdf", pagesize=letter, invariant=1)
forms.beginForm("Inner")
for row in range(20):
    forms.drawString(36, 30 + 10 * row, f"Nested Form row {row:02d} 0123456789")
forms.endForm()
forms.beginForm("Outer")
forms.doForm("Inner")
forms.endForm()
for page in range(15):
    for offset in (10, 255, 500):
        forms.saveState()
        forms.translate(0, offset)
        forms.doForm("Outer")
        forms.restoreState()
    forms.showPage()
forms.save()
PY
python tools/smoke_extraction.py horizontal-48.pdf
python tools/smoke_extraction.py nested-form-15.pdf
```

기준·후보를 각각 설치한 별도 환경에서 같은 바이트의 입력으로 실행한다. 프로세스 순서를 A→B, B→A로 교차하고, 최초와 반복을 따로 기록한다. `extract_pdf`의 raw CPU·wall과 `parse_pdf(…, decision_config=DecisionConfig(enabled=False)).to_json(indent=None)`의 전체 CPU·wall을 구분한다. Python GC 시간과 출력 포함 peak RSS도 기록한다. UTF-8 전체 길이·SHA, 원문 ID·순서, 행렬·색, 중첩 Form과 벡터/이미지를 대조한다. 게이트·커널 계수는 시간 측정과 별도로 수집한다.

실험 휠의 간단한 교차 실행 예시다. `horizontal-48.pdf on`을 `horizontal-48.pdf off`, `nested-form-15.pdf on/off`로 바꿔 각 프로세스를 새로 실행한다. `off`는 실험의 비공개 대조 토글이다. 기준 휠은 동일 스크립트에 `base`를 전달한다. 이 예시는 Python GC 시간을 따로 계측하지 않는다.

```sh
python - horizontal-48.pdf on <<'PY'
from hashlib import sha256
from resource import getrusage, RUSAGE_SELF
from sys import argv
from time import perf_counter, process_time
from pdfgyeol import DecisionConfig, api, parse_pdf

pdf, mode = argv[1:]
if mode == "off":
    from pdfgyeol import _native_extraction
    _native_extraction._USE_COMPACT_HORIZONTAL_PLAN = False

extract = api.extract_pdf
def timed_extract(*args, **kwargs):
    cpu, wall = process_time(), perf_counter()
    result = extract(*args, **kwargs)
    print("raw seconds:", process_time() - cpu, perf_counter() - wall)
    return result

api.extract_pdf = timed_extract
for repeat in range(2):
    cpu, wall = process_time(), perf_counter()
    document = parse_pdf(pdf, decision_config=DecisionConfig(enabled=False))
    output = document.to_json(indent=None)
    print("total seconds:", repeat, process_time() - cpu, perf_counter() - wall)
    print("peak ru_maxrss:", getrusage(RUSAGE_SELF).ru_maxrss)
    data = output.encode("utf-8")
    print("UTF-8 bytes and SHA-256:", len(data), sha256(data).hexdigest())
    del document, output, data
PY
```

### 다음 제품 개발 순서

1. 고정 #27에서 새 분기를 만들고 위의 두 합성 입력과 공유 가능한 일반·Form PDF로 기준치를 기록한다. 수평 show 체크포인트는 재현용으로 사용한다. 출력·정확도·공개 계약이 같고 대표 PDF의 원문 추출·파싱+JSON에서 반복적으로 느려지거나 메모리가 악화되지 않으면, 속도가 측정상 동등해도 대형 검증으로 넓히고 PR에서 검토한다. 같은 휠 켬/끔 및 부모와 순서를 교차해 회귀와 측정 편차를 구분한다.
2. 다음 기능 단위는 **일반 페이지와 Form의 원문 생성 전체**다. 장치가 확정한 좌표·색·텍스트·vector/image 및 원본 ID를 한 순회에서 생산할 수 있는 소유 경계를 먼저 검증한다. 이전 대형 표본의 원문 추출은 약 14.2 CPU초, 그 안의 실제 원문 조립 계측은 약 5.1초였다. 포함 시간을 합산하지 않는다. 사용자 장치·콜백과 Form 리소스 변경은 기존 경로에서 한 번 처리한다. 준비·전달·GC를 포함해 반복되는 비용 증가가 있는지 확인한다.
3. 원문을 읽기 순서·표와 연결한 뒤 보험의 페이지 간 조문·특약·별표 상태 및 소유를 문서 단위로 검증한다. 고정 compact 출력도 약 12.6~13초가 걸렸다. 직렬화는 생산 단계가 소유한 데이터에서 중복 투영 없이 해결할 수 있을 때 검토하고 현재 공개 인코더·파일 쓰기 계약을 유지한다.
4. 채택 후보는 268·1,057쪽과 무적중 입력을 먼저 비교한다. 이후 전체 1,374쪽 세 모드 JSON 30건, 원문 ID·보험 gold·오프라인 Decision 45건 및 CLI를 대조한다. 공개 생성자·descriptor·예외 identity·감사, ABI3와 macOS/순수 Python/Linux 양쪽 설치, 정확한 head의 빌드 전용 CI를 검증한다. 기존 PR의 통합 순서와 승인된 release 절차는 별도로 확인한다.
