**여러 단으로 나뉜 PDF 본문을 읽는 순서대로 추출하고, 표의 각 셀을 원문 위치와 대조하려면 PDF결을 쓰세요.**

**한국어** · [English](README.en.md)

<p align="center">
  <img src="assets/otter.png" width="190" alt="물에 누워 두 단짜리 문서의 읽기 순서를 앞발로 따라가는 수달">
</p>

<h1 align="center">PDF결</h1>

PDF결(`pdfgyeol`)은 Python API와 CLI로 사용할 수 있습니다. 읽기 순서에 맞춘 텍스트와 글자 좌표·표 셀을 담은 UTF-8 JSON을 제공합니다. 설치 후 기본 파싱은 오프라인에서 실행됩니다.

Rust 확장이 설치된 환경에서는 기존 `parse_pdf()` 호출과 CLI가 지원되는 원문 추출, 레이아웃·표 판정, 보험 약관의 반복 여백 분류에 Rust를 사용합니다. Compact JSON 인코더는 Python API에서 선택할 수 있습니다.

## 주요 기능

- **읽기 순서**를 페이지의 제목과 단 배치에서 추론합니다. 텍스트와 그 근거가 된 원문 글자·좌표를 함께 제공합니다.
- **표 구조**를 행과 셀로 나눕니다. 병합 셀, 빈 셀, 중첩 표를 표현하고 각 셀에서 원문을 찾을 수 있습니다.
- **Decision**을 켜면 순서가 모호한 일부 영역에서 이미 찾은 후보를 비교합니다. [설정과 전송 범위](#선택-기능-decision)

## 파서 동작 방식

<a href="docs/parser-flow.png"><img src="docs/parser-flow.png" width="504" alt="PDF 글자와 좌표 추출 → 단·표 복원 → 읽기 순서 확정 → 텍스트·JSON 출력. 모호한 영역에는 선택적으로 Decision을 적용합니다."></a>

단계별 입력과 출력은 대화형 동작도에서 살펴볼 수 있습니다. HTML 파일을 내려받아 브라우저에서 여세요. [대화형 동작도](docs/parser-flow.html)

## 실제 PDF에서 비교한 결과

| 평가 항목 | PDF결 기본 | pdfplumber 기본 | PyMuPDF 기본 |
| --- | ---: | ---: | ---: |
| 보험 약관 6쪽에서 기준 문구를 올바른 순서로 읽은 쌍 | 90/90 | 84/90 | 86/90 |
| 비보험 문서 8쪽에서 기준 문구를 올바른 순서로 읽은 쌍 | 60/80 | 51/80 | 60/80 |
| 열차 시간표에서 역과 열차에 맞는 시간 | 0/12 | 12/12 | 12/12 |

보건 안내문·세무 양식·논문의 텍스트에서는 PDF결과 PyMuPDF가 60쌍을 모두 맞혔습니다. 그림 속 본문 20쌍은 세 파서 모두 읽지 못했습니다. PDF결은 약관 표의 번호·항목명 51쌍을 복원했습니다. 열차 시간표는 선분 수가 기본 상한을 초과해 건너뛰었고, 같은 페이지에서 상한을 1,600으로 올리자 12개 셀을 모두 복원했습니다. [비보험 5개 분야의 자료와 재현 방법](docs/benchmarks-general.md) · [가명 처리한 보험사별 결과와 처리 시간](docs/benchmarks-insurance.md)

### Rust 이식 전후 처리 시간

같은 PDF의 파싱부터 compact UTF-8 JSON 생성까지, 병합 전 `main` 대비 **기본 경로의 CPU 시간은 21~40%**, **Rust JSON을 선택하면 38~62%** 줄었습니다.

| 입력 | 병합 전 | 현재 기본 | 현재 + Rust JSON |
| --- | ---: | ---: | ---: |
| 15쪽 | 0.92초 | 0.73초 (−21%) | 0.57초 (−38%) |
| 48쪽 | 1.60초 | 1.07초 (−33%) | 0.77초 (−52%) |
| 268쪽 (PDF 4개 합계) | 9.91초 | 6.14초 (−38%) | 4.47초 (−55%) |
| 1,057쪽 | 56.76초 | 34.29초 (−40%) | 21.47초 (−62%) |

macOS arm64와 CPython 3.12.11에서 두 커밋 모두 Rust 확장을 포함한 휠로 설치했습니다. 실행 순서를 뒤집어 두 번 잰 CPU 시간의 평균입니다. 1,057쪽의 실제 경과 시간은 59.09초 → 36.23초 → 21.53초였습니다. 비교한 모든 PDF에서 세 경로의 JSON 출력이 바이트 단위로 일치했습니다. [병합 전 기준 커밋](https://github.com/choijhyeok/pdfgyeol/commit/7bc3f4f70ada61317de815794c41f04a34e5b3b1) · [병합 후 기준 커밋](https://github.com/choijhyeok/pdfgyeol/commit/b98408085d61c6a5fedc359787fbb86b6ee8e3f1)

## 설치

**Python 3.11 이상**이 필요합니다. 아래 예제는 GitHub의 `main` 소스 기준입니다.

```sh
git clone https://github.com/choijhyeok/pdfgyeol.git
cd pdfgyeol
```

저장소 루트에서 가상 환경을 만든 뒤 설치합니다. 다음 활성화 명령은 macOS/Linux 기준입니다. Windows PowerShell에서는 `.venv\Scripts\Activate.ps1`을 실행합니다.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
```

Windows에서 가상 환경을 만들 때는 `py -3 -m venv .venv`를 사용할 수 있습니다. 설치에는 빌드·실행 의존성을 내려받을 수 있는 환경이 필요합니다.

기본 소스 설치는 Python 경로를 사용합니다. Rust와 Cargo가 있는 CPython 환경에서는 아래 명령으로 가속 모듈을 포함해 빌드합니다.

```sh
PDFGYEOL_BUILD_RUST=1 python -m pip install .
```

Windows PowerShell에서는 설치 전에 `$env:PDFGYEOL_BUILD_RUST = '1'`을 설정합니다. 호환되는 네이티브 휠은 Rust 없이 설치할 수 있습니다.

## 빠른 시작

### CLI로 JSON 저장하기

두 단의 강변 관찰 기록과 수심 표가 들어 있는 한 쪽짜리 예제입니다. [예제 생성기](examples/make_riverside_notes.py)는 Python 표준 라이브러리만 사용합니다. 아래 명령은 저장소 루트에서 실행합니다.

```sh
python examples/make_riverside_notes.py riverside-notes.pdf
pdfgyeol riverside-notes.pdf --output riverside-notes.json
```

`--output`을 생략하면 JSON을 표준 출력으로 보냅니다. 파일을 저장할 때는 새 경로를 지정하세요. 자신의 PDF를 처리하려면 첫 인수를 해당 파일 경로로 바꾸면 됩니다.

### Python으로 읽기 순서와 표 확인하기

```python
from pdfgyeol import parse_pdf

document = parse_pdf("riverside-notes.pdf")
page = document.pages[0]
table = page.layout.tables[0]

print(page.text)
print()
for row in table.rows:
    print([page.cell_text(cell.id) for cell in row.cells])
```

PDF에는 오른쪽 단을 먼저 그렸지만, 출력은 제목에서 왼쪽 단, 오른쪽 단, 표 순으로 이어집니다. 뒤의 세 줄은 같은 표를 행과 셀로 읽은 결과입니다.

```text
Riverside field notes
Morning fog covered the west bank.
The footpath opened after sunrise.
Two herons stood near the reeds.
The west team finished at nine.
Wind picked up on the east bank.
The team walked past the bridge.
They noted ripples by the sluice.
The east team finished at ten.
Bank
Depth (cm)
West
42
East
36

['Bank', 'Depth (cm)']
['West', '42']
['East', '36']
```

`document.to_dict()`와 `document.to_json()`으로 CLI와 같은 구조를 얻을 수 있습니다. 영역 순서는 `pages[].layout.reading_order`에 있고, 영역·줄에서 `pages[].source.fragments`의 원문 글자와 좌표를 참조할 수 있습니다. [API와 JSON 문서](docs/api-cli.md#구조와-읽기-순서)

### Python에서 Rust JSON 선택하기

```python
from pdfgyeol import parse_pdf, to_compact_json_bytes

document = parse_pdf("riverside-notes.pdf")
data = to_compact_json_bytes(document, rust=True)
```

`data`는 마지막 줄바꿈을 포함한 compact UTF-8 `bytes`입니다. 이 선택은 `parse_pdf()`의 결과를 그대로 전달할 때 지원됩니다. `rust=True`를 생략하거나 Rust 확장이 설치되지 않은 환경에서는 Python 인코더를 사용합니다. 들여쓰기와 문자열 반환에는 `document.to_json()`, 명령줄의 파일 출력에는 `--output`을 사용하세요. [반환값과 지원 범위](docs/api-cli.md#compact-utf-8-바이트)

## 선택 기능 Decision

Decision은 기본으로 꺼져 있습니다. Python에서 `pdfgyeol.host`를 선택하면 이후 `parse_pdf()` 호출에서 모호한 영역을 채점합니다. Azure의 System One 배포를 사용하려면 배포의 전체 채점 URL과 API 키를 설정합니다.

```python
import os
import pdfgyeol

pdfgyeol.host = "ms"
pdfgyeol.endpoint = os.environ["AZURE_OPENAI_ENDPOINT"]
pdfgyeol.apikey = os.environ["AZURE_OPENAI_API_KEY"]
pdfgyeol.model = os.getenv("DECISION_MODEL_DEPLOYMENT")  # 생략 시 Decision-1.1
document = pdfgyeol.parse_pdf("riverside-notes.pdf")
```

`"jev"`와 `"openai"`에는 기본 채점 URL이 있으며 각 서비스의 키를 사용합니다. `"custom"` 또는 `"local"`에는 호환 채점 URL을 직접 지정합니다. `pdfgyeol.host = None`으로 선택을 해제하거나, `decision_config=pdfgyeol.DecisionConfig(enabled=False)`를 넘겨 호출 한 번만 끌 수 있습니다. CLI에서는 `--decision`과 기존 Azure 환경 변수를 사용합니다. [제공자별 설정과 로컬 Ollama 예제](docs/decision.md#명시적-설정과-전송-범위)

서로 다른 유효 후보가 발견되면 해당 영역의 제한된 텍스트 발췌, 배치, 후보 순서를 채점 주소로 보냅니다. 응답은 기존 후보의 점수로 쓰며, 채점에 실패하거나 점수 차이가 충분하지 않으면 기하 규칙의 순서를 유지합니다. 선택과 보류는 JSON에 기록됩니다.

새로 만든 합성 문서의 독립 검증 표본 6개에서 실제 순서 교정은 **0건**이었습니다. PDF결은 기본 임곗값을 유지합니다. [Decision 검증 결과](docs/decision-validation.md)

## 지원 범위

텍스트 레이어가 있는 PDF를 대상으로 합니다. 이미지 전용 페이지에서는 이미지의 위치 정보를 남기지만 OCR로 글자를 인식하지는 않습니다. 가로쓰기와 왼쪽에서 오른쪽으로 읽는 배치가 중심이며, 세로쓰기·오른쪽에서 왼쪽으로 읽는 배치·테두리가 불완전하거나 없는 표에서는 순서나 셀 귀속이 틀릴 수 있습니다. [레이아웃 규칙과 한계](docs/layout.md#검증과-한계)

한국어 보험 약관에 `--insurance` 또는 `parse_pdf(..., insurance=True)`를 쓰면 문서 전체의 제목 스타일과 줄 위치를 바탕으로 조·특약·별표의 소속을 표시합니다. 기존 줄을 참조하며 로컬에서 동작합니다. [보험 약관 옵션](docs/insurance.md)

## 문서

- [Python API, CLI와 JSON 형식](docs/api-cli.md)
- [원문 글자, 좌표와 페이지 상태](docs/extraction.md)
- [단, 영역과 표를 읽는 규칙](docs/layout.md)
- [Decision 설정과 검증](docs/decision.md)

## 라이선스

PDF결과 강변 관찰 예제는 [MIT 라이선스](LICENSE)로 제공됩니다.
