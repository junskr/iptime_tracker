# iptime_tracker
[![hacs_badge][hacs-shield]][github-repository]
[![version_badge][version-shield]][github-repository]
[![BuyMeCoffee][buymecoffee-shield]][buymecoffee]

ipTIME Tracker for Home Assistant #HA 

### 개요
- ipTIME 공유기의 트래커를 HA Component로 개발하였습니다.
- 공유기 무선랜에 연결된 단말기의 MAC주소를 기반으로 연결 상태를 파악합니다.
- v2.0.0부터 Home Assistant 화면에서 설정합니다(config entry 방식). 기존 YAML 설정은 처음 재시작할 때 자동으로 옮겨집니다. → [v1.x에서 올릴 때](#v1x에서-올릴-때)
- 휴대폰 한 대에 MAC 주소를 여러 개 넣을 수 있습니다. 아이폰·안드로이드폰처럼 Wi-Fi(SSID)마다 다른 주소를 쓰는 휴대폰도 어느 Wi-Fi에 연결되든 재실로 판단합니다.
- 신형(베타)·모바일·구형 관리페이지를 자동으로 구분하고, EasyMesh로 연결된 기기도 합쳐서 봅니다.
- 관리페이지 접속을 위해 문자열 입력(Captcha) 사용을 해제해야합니다.
  - "세션방식 / 수동입력 / 3회 이상 로그인 실패 시 사용"으로 설정하시면 Tracker와 보안을 동시에 챙길 수 있습니다.
<br> => 메뉴 -> 고급 설정 -> 시스템 관리 -> 관리자 설정 -> 로그인 인증 방법 설정
<br><img src="image/iptime_tracker_02.png" width=70% height=70%/>
- Home Assistant 출력
<br><img src="image/iptime_tracker_01.png" width=30% height=30%/>


<br>

## Version History
| Version | Date        | 내용                                                                                 |
| :-----: | :---------: | ------------------------------------------------------------------------------------ |
| v1.0.0  | 2021.08.14  | Release beta version.                                                                |
| v1.0.1  | 2021.11.19  | Modified logging level.                                                              |
| v1.1.0  | 2021.11.22  | Changed algorithm. (Mobile UI -> PC UI) <br> 특징 - Mobile UI: 안정성, PC UI: 호환성  |
| v1.2.0  | 2021.11.22  | Changed algorithm. (PC UI -> Integrated)                                             |
| v1.2.1  | 2021.11.22  | Removed unnecessary log messages.                                                    |
| v1.2.2  | 2021.11.23  | Changed the variable name. (scan_interval -> interval_seconds)                       |
| v1.3.0  | 2021.11.24  | Update to support mesh networks.                                                     |
| v1.3.1  | 2021.11.26  | Fixed bugs related to the Mesh networks.                                             |
| v1.3.2  | 2021.12.27  | Fixed bugs related to the Mesh networks.                                             |
| v1.4.0  | 2023.08.18  | Fixed bugs related to page requests.                                                 |
| v1.5.0  | 2024.05.24  | Update to support Beta UI.                                                           |
| v1.6.0  | 2024.05.27  | Update to support mesh networks for Beta UI.                                         |
| v1.6.1  | 2024.05.27  | Removed output functions for debugging.                                              |
| v1.6.2  | 2025.09.14  | Fixed compatibility with beta UI changes.                                            |
| v2.0.0  | 2026.12.08  | Rewritten as a UI (config entry) integration. YAML is imported automatically. <br> 휴대폰 한 대에 MAC 주소 여러 개(SSID별 개인 Wi-Fi 주소) 지원 |

<br>

## Installation
- Home Assistant 2026.11 이상이 필요합니다.
### Manual
- HA 설치 경로의 custom_components 폴더에 iptime_tracker 폴더를 복사하여 넣어줍니다.<br>
  `<config directory>/custom_components/iptime_tracker/`<br>
- Home-Assistant 를 재시작합니다<br>
### HACS
- HACS > Integretions > 우측상단 메뉴 > Custom repositories 선택
- 'https://github.com/junskr/iptime_tracker' 주소 입력, Category에 'integration' 선택 후, 저장
- HACS > Integretions 메뉴 선택 후, '[KR] ipTIME Tracker' 검색하여 설치

<br>

## Configuration
1. 설정 > 기기 및 서비스 > 통합구성요소 추가 > **ipTIME Tracker**
2. 공유기 관리페이지 주소(예: `192.168.0.1`), 관리자 아이디, 비밀번호를 입력합니다. 관리페이지를 HTTPS로 쓸 때만 `https://`를 붙입니다.
3. 지금 무선으로 연결된 기기 목록에서 추적할 휴대폰을 고릅니다. 연결되어 있지 않은 기기는 MAC 주소를 직접 입력합니다.
   - 고른 기기마다 `iPhone (f2:12:34:56:78:9a)`처럼 '기기 이름 (MAC 주소)' 이름의 추적 기기가 만들어집니다. 엔티티 ID도 이 이름으로 정해집니다(`device_tracker.iphone_f2_12_34_56_78_9a`).
4. 만들어진 `device_tracker` 엔티티를 구성원(person)의 추적 기기에 추가합니다.

### 추적 기기 관리
통합구성요소 화면(설정 > 기기 및 서비스 > ipTIME Tracker)에 휴대폰마다 **추적 기기** 항목이 있습니다.
- **추가**: **추적 기기 추가**를 누르고 이름을 적은 뒤, 연결된 기기 목록에서 고르거나 MAC 주소를 입력합니다. 이름을 비워 두면 '기기 이름 (MAC 주소)'로 정합니다.
- **변경**: 항목의 ⋮ > **재구성**에서 이름을 바꾸고 MAC 주소를 더하거나 뺍니다. 엔티티 ID는 그대로이고 표시 이름만 바뀝니다.
- **삭제**: 항목의 ⋮ > **삭제**. 그 휴대폰의 엔티티도 함께 지워집니다.
- MAC 주소 하나는 한 추적 기기에만 넣을 수 있습니다.

### Wi-Fi(SSID)마다 MAC 주소가 다를 때 (아이폰·안드로이드)
아이폰(iOS 14 이상)과 안드로이드폰(10 이상)은 기본 설정에서 Wi-Fi 네트워크(SSID)마다 다른 임의 MAC 주소를 씁니다. 주파수가 아니라 Wi-Fi 이름이 기준이라, 예를 들어 2.4GHz용 `home`과 5GHz용 `home5G`가 따로 있으면 같은 폰이 두 Wi-Fi에서 서로 다른 MAC 주소로 보입니다.
- 그 휴대폰이 접속하는 Wi-Fi의 주소를 모두 같은 추적 기기에 넣으세요. 그중 하나라도 연결되어 있으면 재실이고, 모두 '외출 판정 유예'보다 오래 없을 때만 외출입니다.
- 그 Wi-Fi에 잠깐 연결한 뒤 재구성 화면의 연결된 기기 목록에서 고르는 것이 가장 쉽습니다. 폰에서 직접 확인하려면:
  - 아이폰: 설정 > Wi-Fi > 해당 Wi-Fi 옆 ⓘ > **Wi-Fi 주소**
  - 안드로이드: Wi-Fi 설정에서 해당 네트워크의 상세 정보 (메뉴 이름은 제조사마다 다릅니다)
- 주소가 주기적으로 바뀌는 설정이면 추적이 끊깁니다. 아이폰은 **개인 Wi-Fi 주소**가 **순환**이면 **고정**이나 **끔**으로 바꾸세요.
- 아이폰의 네트워크 설정 재설정, 안드로이드의 공장 초기화, 폰 교체처럼 주소가 바뀌면 재구성에서 새 주소를 넣으세요.

<br>

## Options
통합구성요소 > ipTIME Tracker > 구성(톱니바퀴)에서 바꿉니다. 저장하면 바로 다시 불러옵니다.

| 옵션              | 기본값   | 설명                                                                                          |
| ----------------- | -------- | --------------------------------------------------------------------------------------------- |
| 조회 간격         | 5초      | 공유기 접속 목록을 읽는 간격 (5~300초)                                                        |
| 외출 판정 유예    | 5초      | 휴대폰의 MAC 주소가 모두 목록에서 사라진 뒤 외출로 판정하기까지 기다리는 시간. 돌아오면 다음 조회에서 바로 재실이 됩니다. |
| 최소 신호 세기    | -81 dBm  | 신호가 이보다 약하면 연결되어 있어도 없는 것으로 봅니다. 0이면 끕니다. 신형 관리페이지와 EasyMesh만 신호 세기를 알려 줍니다. |
| 관리페이지 방식   | 자동     | 자동 판별이 틀릴 때만 직접 고릅니다.                                                          |

- 기본값은 v1.x와 같습니다(5초마다 조회, 두 번 연속 목록에 없으면 외출, 신호 -81 dBm 미만은 무시).

<br>

## v1.x에서 올릴 때
- `configuration.yaml`의 `device_tracker:` 아래 `platform: iptime_tracker` 설정은 v2.0.0 설치 후 처음 재시작할 때 **한 번** 자동으로 가져옵니다.
  - `interval_seconds`는 조회 간격이 되고, 외출 판정 유예도 같은 값이 되어 v1.x처럼 두 번 연속 목록에 없을 때 외출로 바뀝니다.
  - `targets`에서 `name`이 같은 항목은 휴대폰 한 대(MAC 주소 여러 개)로 묶입니다.
  - 가져온 뒤에는 YAML을 바꿔도 반영되지 않습니다. 설정은 기기 및 서비스 화면에서 바꿉니다.
- 가져오기가 끝나면 설정 > 수리(Repairs)에 알림이 뜹니다. 알림 내용대로 정리하세요.
  1. `configuration.yaml`에서 `platform: iptime_tracker` 항목을 지웁니다.
  2. `known_devices.yaml`에서 `iptime_`로 시작하는 예전 항목을 지웁니다.
  3. Home Assistant를 다시 시작합니다.
- **엔티티 ID가 바뀝니다.** v1.x는 `device_tracker.iptime_<이름>`, v2.0.0은 `device_tracker.<이름>`입니다(예: `iptime_galaxy` → `galaxy`). 자동화·스크립트·구성원(person)에서 쓰던 엔티티를 바꿔 주세요. 예전 ID를 계속 쓰려면 위 1~3을 마친 뒤 새 엔티티의 설정에서 엔티티 ID를 `device_tracker.iptime_<이름>`으로 바꾸면 됩니다.
- 상태 속성은 `ip`, `mac`, `host_name`만 남습니다. `rssi`, `stay_time`, `band`, 트래픽 값처럼 매번 바뀌는 값은 레코더 기록을 늘리기 때문에 넣지 않았습니다.
- 공유기 연결 실패나 비밀번호 오류로 가져오지 못하면 수리 알림이 뜨고, 다음 재시작 때 다시 시도합니다. 화면에서 직접 추가해도 됩니다.
- YAML 방식 기기 추적기는 Home Assistant 2027.5부터 동작하지 않습니다.

<br>

## 동작 방식
- **재실 판단**: 접속 목록에 휴대폰의 MAC 주소 중 하나라도 있으면 `home`, 외출 판정 유예보다 오래 모두 없으면 `not_home`입니다.
- **다시 불러오기·재시작**: 설정을 바꾸거나 HA를 재시작한 직후 첫 조회에 잠깐 빠진 휴대폰은, 그 전에 `home`이었다면 바로 외출로 바꾸지 않고 외출 판정 유예를 기다립니다.
- **구성원(person) 우선순위**: 공유기 연결 방식 트래커라서 `home`일 때 GPS 트래커보다 우선합니다. `not_home`일 때는 GPS 트래커를 따릅니다.
- **통신 실패**: 3회 연속 실패까지는 마지막 상태를 유지하고, 그 뒤에는 `unavailable`로 바뀌며 60초 간격으로 다시 시도합니다. 유지하는 동안에는 외출 판정 시간이 흐르지 않습니다.
- **로그인**: 세션이 만료되면 자동으로 다시 로그인합니다. 비밀번호가 틀리거나 캡차를 요구하면 조회를 멈추고 재인증 알림을 띄웁니다(로그인 반복으로 공유기에 캡차가 걸리는 것을 막기 위해서).
- **통신 라이브러리**: ipTIME 관리페이지 응답 헤더에 비정상 문자가 섞여 있어 HA 기본 HTTP 라이브러리(aiohttp)가 받지 못합니다. 그래서 requests를 쓰고, 요청과 응답 해석은 모두 이벤트 루프 밖에서 처리합니다.

<br>

## 문제 해결
- **진단 정보**: 통합구성요소 > ipTIME Tracker > ⋮ > 진단 정보 다운로드. 공유기 모델, 감지된 관리페이지 방식, EasyMesh 여부, 마지막으로 해석하지 못한 응답의 앞부분이 들어 있습니다. 아이디와 비밀번호는 가려지고, 추적하지 않는 기기는 MAC 주소 앞 3바이트(예: `aa:bb:cc:xx:xx:xx`)만 남습니다. 추적 기기는 이름, MAC 주소, IP, 호스트 이름이 그대로 들어 있으니 이슈에 올리기 전에 지워 주세요.
- **디버그 로그**: 같은 메뉴에서 '디버그 로깅 사용'을 켜면 세션 만료 후 다시 로그인, 관리페이지 방식 판별, EasyMesh 확인, 조회 실패 기록이 남습니다.
- **연결 실패**: HA에서 공유기 관리페이지 주소로 접속할 수 있는지 확인하세요.

<br>

## Development
```bash
pip install pytest-homeassistant-custom-component
pytest              # 설정 화면, 트래커, 공유기 클라이언트, YAML 가져오기
pytest tests_e2e    # 실제 HTTP로 가짜 공유기와 통신 (blocking call 감지를 켜므로 따로 실행)
```
- HA 2026.11용 pytest-homeassistant-custom-component가 아직 없어서, `tests/ha_preload.py`가 2026.10용(0.13.375)을 2026.11에서 쓸 수 있게 맞춰 줍니다.
- `tests/fake_router.py`는 세 가지 관리페이지 방식과 EasyMesh를 흉내 내는 테스트용 서버입니다. 실제 공유기 응답과 다른 점이 확인되면 이 파일과 `api.py`를 함께 고칩니다.

<br>

## Contributions are welcome!
커피 한잔의 후원은 개발자가 더욱 적극적으로 일할 수 있게 도와줍니다 :)

### 카카오 후원
<a href="https://qr.kakaopay.com/281006011000008928577354" target="_blank"><img src="https://cdn.buymeacoffee.com/uploads/project_updates/2021/11/d6086f085872c4e2757e9a6a9ebd6911.png" alt="Buy Me A Coffee" height="130" width="130"></a>

<br><br>

### 토스 후원
<a href="supertoss://send?amount=0&bank=%EC%B9%B4%EC%B9%B4%EC%98%A4%EB%B1%85%ED%81%AC&accountNo=3333025959265&origin=qr" target="_blank"><img src="https://cdn.buymeacoffee.com/uploads/project_updates/2021/11/2f12e572621f20bb186d25a36b58b68c.png" alt="Buy Me A Coffee" height="130" width="130"></a>

<br><br>

### 커피 후원
<a href="https://www.buymeacoffee.com/junskr" target="_blank"><img src="https://cdn.buymeacoffee.com/buttons/default-orange.png" alt="Buy Me A Coffee" height="41" width="174"></a>

---

[hacs-shield]: https://img.shields.io/badge/HACS-Custom-41BDF5
[version-shield]: https://img.shields.io/badge/version-v2.0.0-blue
[buymecoffee-shield]: https://img.shields.io/badge/buy%20me%20a%20coffee-donate-yellow.svg
[buymecoffee]: https://www.buymeacoffee.com/junskr
[github-repository]: https://github.com/junskr/iptime_tracker
