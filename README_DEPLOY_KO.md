# GABRIEL QUANT — 3분 무료 배포 가이드 (GitHub Pages + 자동 갱신)

비개발자분도 그대로 따라 하시면 **아이폰 홈 화면 앱(PWA)**으로 바로 쓸 수 있고, 평일 장 마감 후 **GitHub Actions가 자동으로 데이터를 갱신**합니다.

---

### 1단계: GitHub 무료 가입 & 저장소(Repository) 만들기 (1분)
1. [https://github.com](https://github.com) 접속 → 무료 회원가입(또는 로그인).
2. 우측 상단 **`+` → `New repository`** 클릭.
3. **Repository name**: `gabriel-quant` 입력.
4. **Public** 선택 (무료 GitHub Pages 필수).
5. 하단 **`Create repository`** 버튼 클릭.

---

### 2단계: 압축 파일 내용 업로드하기 (1분)
1. 내려받은 `gabriel_quant_pages_bundle.zip` 압축을 풉니다.
2. 생성한 GitHub 저장소 화면에서 **`uploading an existing file`** 클릭.
3. 압축을 푼 폴더 **안의 모든 파일과 폴더**(`index.html`, `manifest.json`, `icon.svg`, `icon-180.png`, `requirements.txt`, `data/`, `scripts/`, `.github/`)를 그대로 드래그 앤 드롭합니다.
   - 주의: **`.github` 폴더는 숨김 폴더**일 수 있습니다. Mac은 `Cmd + Shift + .`, Windows는 파일 탐색기 `보기 → 숨긴 항목`을 켜서 `.github/workflows/update_screener.yml`까지 꼭 포함해 올려 주세요.
4. 하단 **`Commit changes`** 버튼 클릭.

---

### 3단계: GitHub Pages 켜기 & 자동 갱신 허용 (30초)
1. 저장소 상단 **`Settings` → 왼쪽 `Pages`** 클릭.
2. `Source`를 **`Deploy from a branch`**, Branch를 **`main` / `(root)`**로 선택하고 **`Save`**.
   - 1~2분 뒤 상단에 **`https://아이디.github.io/gabriel-quant/`** 주소가 표시됩니다.
3. 상단 **`Settings` → 왼쪽 `Actions → General`** 클릭.
   - 하단 `Workflow permissions`에서 **`Read and write permissions`** 선택 후 **`Save`**.
4. 상단 **`Actions`** 탭 → **`Update GABRIEL QUANT Screener Data`** → **`Run workflow`**로 첫 수동 갱신을 테스트할 수 있습니다.
   - 이후 평일 **20:30 KST**(한국장 마감 후)와 **07:30 KST**(미국장 마감 후)에 자동으로 `data/screener_data.json`이 업데이트됩니다.

---

### 4단계: 아이폰 홈 화면에 앱처럼 추가하기 (30초)
1. 아이폰 **Safari**에서 위에서 발급된 `https://아이디.github.io/gabriel-quant/` 주소로 접속합니다.
2. 하단 **공유 버튼(네모+위 화살표)** → **`홈 화면에 추가`** → 우측 상단 **`추가`**.
3. 바탕화면에 **`GABRIEL QUANT`** 아이콘이 생성됩니다!

---

### ⚠️ 데이터 한계 및 투명 안내
- 본 패키지는 **API 키 없이 무료 `yfinance` 일봉 데이터**만으로 60종목(국내 44·미국 16)을 자동 갱신합니다.
- **실시간 1~5분봉·체결강도·호가잔량·외인/기관/프로그램 수급**은 포함되어 있지 않으며(임의 생성 금지), 종합 점수(0~100)에서 **0점(미확보)** 처리되고 단타 조건(D1~D6)은 **장마감 일봉 프록시**로 동작합니다.
- 향후 실시간 수급·분봉 연동이 필요하시면 한국투자증권(KIS Developers) 또는 키움증권 Open API 발급 후 별도 백엔드를 연결하셔야 합니다.
- 모든 통계와 확률은 `Stage B 참고 통계`이며 투자 자문이 아닙니다.
