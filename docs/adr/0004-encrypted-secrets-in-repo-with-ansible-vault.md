---
status: "accepted"
date: 2026-12-17
outcome: "機密目錄的值與 CI runner 的 GitHub PAT 用 ansible-vault 格式整檔加密後放進 repo（每個環境一份 secrets.vault，PAT 另存 inventories/<正式環境>/ci-runner.vault），推翻「機密不進版控」；加解密只在管理者的 Mac 上用 Python 在行程內呼叫 ansible 的 VaultLib，不用 ansible-vault CLI、不用 sops＋age；vault 密碼一組共用、放密碼管理工具、至少 20 字元，主機、CI、make check 都沒有它。"
notes: "git 歷史裡的舊密文用舊密碼永遠解得開，vault 密碼外洩時這些值要當成已外洩，但換值的流程還沒有；ENV 給錯且機密目錄與 Secret 都不見時會用別的環境的值建 Secret；PAT 在主機上仍以環境變數存在於那次部署的行程；整檔加密，diff 看不出改了哪個值。"
---
**English** | [繁體中文](./0004-encrypted-secrets-in-repo-with-ansible-vault.zh-TW.md)

# 機密目錄的值與 CI runner 的 PAT 用 ansible-vault 格式加密放進 repo，只在 Mac 上用 VaultLib 加解密

> 出處：這份 ADR 搬自另一個 private repo，原始情境是那個 repo（一台同時跑著其他正式服務的主機），不是這個 repo。決策與理由照原文保留，只把公司、主機與 repo 名稱換成中性的說法，ADR 編號換成這個 repo 的編號。內文提到的 PRD、issue、報告、檔案路徑與沒有搬過來的 ADR 都在原 repo，這裡不一定存在。這個 repo 的現況見 [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)。

**這個 repo 的現況跟這份決策不同：加密檔不進版控。** repo 會公開，公開的加密檔可以被離線暴力破解，所以 `inventories/<環境>/ci-runner.vault` 由 `.gitignore` 擋住，只放在管理者的 Mac、另外備份；機密目錄與它的值在這個 repo 不存在。加解密的做法（Mac 上用 VaultLib、vault 密碼只在 Mac）沿用。現況見 [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)。

## Context and Problem Statement

資料庫密碼與 S3 access key 這幾個值，只存在主機的機密目錄 `主機上的機密目錄 `/etc/<repo>/secrets/`` 與叢集的 Secret。正式主機的部署機就是主機本身（`ansible_connection: local`），主機磁碟壞掉、或重灌前沒先搬走，這些值就救不回來；想查某個帳號的密碼也只能上主機 `sudo cat`。CI runner 共用池的 GitHub PAT 只在叢集的 Secret 與部署者 Mac 上的一個明文檔，每次 `make deploy-runner` 都要從那個檔用管線送一次。

到這份決策之前，repo 的規則是「機密不進版控，只放在部署機上」（README、`.rulesync/rules/overview.md`）。要決定的是：這些值的第二份放在哪、用什麼加密、誰能解、vault 密碼怎麼保管，以及外洩時能做到什麼。需求與驗收條件在 原 repo 的 PRD `2026-12-09-encrypted-secrets-backup`，決策編號 D1 到 D12 照 PRD〈決策紀錄〉。

## Decision Drivers

* 主機磁碟壞掉時，新叢集要能沿用同一組帳密，管理者也要能不上主機就查值。
* 主機上不能有任何能解密的東西：主機是共用的，也是部署機；CI 與 `make check` 不能需要 vault 密碼。
* 不多打包、不多維護一套服務：主機連不到外部的 secret manager，airgap 的 bundle 也不想多帶執行檔。
* 值與 vault 密碼不進 argv、環境變數、檔案、shell 歷史與 log（PAT 送到主機那一段是唯一的例外，見下面）。
* PAT 要有一套固定的換法：classic PAT 2027-03-16 到期，fine-grained PAT 核准後也要換。

## Considered Options

* 加密工具
  * ansible-vault 格式，整檔加密，在 Mac 上用 Python 在行程內呼叫 ansible 的 VaultLib
  * ansible-vault 格式，每次呼叫 `ansible-vault` CLI 帶 `--ask-vault-pass`
  * sops＋age，逐值加密
* 第二份放在哪
  * 加密後放進 repo
  * 不放 repo，存密碼管理工具
* PAT 放哪一份
  * 另存 `inventories/<正式環境>/ci-runner.vault`
  * 跟機密目錄的值放同一份 `secrets.vault`

## Decision Outcome

選擇「ansible-vault 格式整檔加密、Mac 上用 VaultLib 加解密、加密檔放進 repo、PAT 另存 `ci-runner.vault`」。

* **ansible-vault 格式，不用 sops＋age**（D1）：匯出與加密都在 Mac 上做（D3），主機不需要加密的能力，sops「主機上只放公鑰」的好處用不到。ansible-vault 跟著 Ansible 已經有，不用多打包 sops 與 age 兩個執行檔。
* **在行程內用 VaultLib，不呼叫 `ansible-vault` CLI**（D8，2026-12-16 使用者改選）：匯出要先解密舊檔比對、再加密新檔，用 CLI 一次要問 3 次密碼；`encrypt` 的 New 與 Confirm 打成另一組一致的密碼也會通過，檔案就悄悄換成新密碼，下次用原本的密碼解不開。「bash 讀一次密碼，經 `--vault-password-file /dev/fd/3` 餵給 CLI」也沒選：ansible 會判斷密碼檔是不是可執行檔，這個路徑的行為沒把握。工具是 `scripts/secrets_vault.py`，由 `make secrets-backup`、`secrets-restore`、`secrets-show`、`ci-pat-store`、`ci-pat-deploy` 呼叫，vault 密碼每次用不回顯的終端機提示問一次。換 vault 密碼仍用 `ansible-vault rekey`：那是一次性的手動操作，新密碼有確認提示，不經過匯出的比對流程。
* **整檔加密，不逐值加密**（D6）：hygiene-check 只要看第一行是不是 `$ANSIBLE_VAULT;1.1;AES256`。逐值加密（`encrypt_string`）看得到鍵名，但檔案本身是明文 YAML，要逐個值檢查。
* **加密後放進 repo，推翻「機密不進版控」**：放 repo 才有主機以外的第二份，CI 也驗得到檔案確實是密文。只存密碼管理工具的話，還原要手動一個一個貼回每個值，CI 也驗不到備份。`.gitignore` 照舊擋明文的 `host_vars`、`*.key`、`*.pem`，機密目錄的明文檔也不進 repo。
* **只在 Mac 上加解密，主機與 CI 沒有 vault 密碼**（D3、D10）：`make secrets-backup` 經 ssh 以 `sudo -n` 讀主機上的機密檔，在 Mac 上加密、內容有變才開分支 commit；`make secrets-restore` 在 Mac 上解密、經 ssh 寫進主機。部署（`deploy-site`、`deploy-shared`、`deploy-<服務>`、`deploy-runner`）不讀加密檔。「部署最後在主機上自動匯出」沒選：主機上要有 vault 密碼才能加密。
* **PAT 另存 `ci-runner.vault`**（D11）：`make secrets-backup` 讀的是主機上的機密檔，主機上沒有 PAT 的明文檔，放同一份的話匯出時得保留檔案裡原有的 PAT；還原的「多了不認得的鍵就停」「解密後鍵數要對」也都要改。兩份用同一組 vault 密碼。runner 只部署在正式主機，所以只有正式環境有 `ci-runner.vault`。
* **PAT 由 Mac 解密、經 ssh 的 stdin 送到主機**（D12）：`deploy_runner.yml` 照舊從環境變數 `CI_LISTENER_PAT`、`CI_PROBE_PAT` 讀。「讓 `deploy_runner.yml` 直接從 stdin 讀」沒選：要改 playbook 的介面。「主機自己解密」沒選：推翻 D3。
* **vault 密碼的保管**（D4）：一組共用的密碼，放密碼管理工具，管理者各自取用。ansible-vault 一份檔案只能用一個密碼解（vault-id 能分多把，但一份密文還是對應一把），做不到每人一把；「印出來放保險箱」查值不方便。第一次建加密檔時密碼至少 20 個字元：密文進 git 歷史後收不回，ansible vault 格式固定 10000 次 PBKDF2，密碼短就能離線暴力猜。

### Consequences

* 好處：主機磁碟壞掉時，`make secrets-restore` 把這些值寫回新主機，新叢集沿用同一組帳密；有 vault 密碼的管理者用 `make secrets-show` 在 Mac 上查值，不用上主機。
* 好處：`make ci-pat-deploy` 從加密檔拿 PAT，部署者不貼 PAT，Mac 上不再需要 PAT 的明文檔；換 PAT 是 runbook 裡固定的步驟。
* 好處：沒有 vault 密碼的人（含 CI、只有 repo 讀取權限的人）只看得到密文，連鍵名都看不到；hygiene-check 在沒有密碼的情況下擋得住明文版的加密檔。
* 代價：**git 歷史裡的舊密文用舊密碼永遠解得開。** vault 密碼外洩或知道密碼的管理者離職時，`ansible-vault rekey` 只保護之後的版本，這些值要當成已經外洩。換這些值要等另開的換密碼流程，在那之前這是接受的風險。PAT 可以在 GitHub 撤銷，撤銷之後舊密文裡的 PAT 就沒用了。
* 代價：`ENV` 給錯時（例如 `ENV=<預發環境>` 卻連到正式主機），還原寫進去的是別的環境的值。已經在的檔案不會被覆蓋，Secret 還在時部署會停在「內容跟叢集裡這些 Secret 不同」；**機密目錄與 Secret 都不見時沒有任何東西擋得住，部署會用別的環境的值建 Secret。** 接受這個風險。
* 代價：PAT 在主機上仍以環境變數 `CI_LISTENER_PAT`、`CI_PROBE_PAT` 存在於那次 ssh 帶起來的 `make deploy-runner` 與 `ansible-playbook` 行程，部署結束就消失。這是「值不進環境變數」的唯一例外：主機上沒有 vault 密碼，只能由 Mac 解密後送明文過去，而 `deploy_runner.yml` 現有的介面就是這兩個環境變數。
* 代價：整檔加密，diff 看不出改了哪個值；兩個管理者各自匯出時 `secrets.vault` 會衝突，解法是在最新的 `dev` 上重跑一次匯出，不手動合併密文。
* 代價：全新主機第一次部署之後，要記得在 Mac 上跑 `make secrets-backup`，部署本身不會提醒。
* 代價：PostgreSQL 的資料與 SeaweedFS 的物件不在 repo 裡，磁碟整顆壞掉時還原回來的密碼對上的是全新、空的資料庫與 bucket。

### Confirmation

* `make hygiene-check`：每個 git 追蹤的 `inventories/*/secrets.vault`、`inventories/*/ci-runner.vault` 第一行是 vault 標頭；沒有跟機密目錄同名的檔案；`github_pat_` 與 `gh[pousr]_` 開頭的 token 都擋。
* `tests/test_secrets_guards.py`：部署用的 playbook、role、`ansible.cfg` 不引用加密檔與 vault 密碼的來源，CI 的 workflow 不引用 vault 密碼；repo 裡每個加密檔第一行是 vault 標頭。
* `tests/test_secrets_vault.py`、`tests/test_secrets_restore.py`、`tests/test_ci_pat_vault.py`：用假的 vault 密碼與假值驗匯出、還原、查值、存 PAT、部署 runner，並搜尋子行程的 argv、環境變數與檔案，確認值不外漏。

## Pros and Cons of the Options

### ansible-vault 格式，Mac 上用 VaultLib 加解密

* 好處：不多打包工具；密碼一次執行只問一次，打錯不會悄悄換密碼；可以先解密舊檔比對內容，沒變就不開分支。
* 壞處：要自己寫一支 Python 工具，ansible-core 2.22 要 Python 3.13 以上，跟專案的 3.12 不同，`Makefile` 另外用 `uv run --no-project` 指定。

### ansible-vault 格式，每次呼叫 CLI 帶 `--ask-vault-pass`

* 好處：不用寫程式。
* 壞處：匯出一次要問 3 次密碼；`encrypt` 的兩次輸入打成另一組一致的密碼也會通過，檔案悄悄換成新密碼。

### sops＋age，逐值加密

* 好處：加密只要公鑰，能每人一把金鑰；逐值加密，diff 看得出改了哪個鍵。
* 壞處：要多打包 sops 與 age 兩個執行檔；加密只在 Mac 上做時，「主機上只放公鑰」的好處用不到。

### 不放 repo，存密碼管理工具

* 好處：git 歷史裡沒有任何密文。
* 壞處：還原要手動一個一個貼回每個值；CI 驗不到備份在不在、是不是密文。

### PAT 跟機密目錄的值放同一份 `secrets.vault`

* 好處：只有一個加密檔。
* 壞處：匯出時主機上沒有 PAT 的明文檔，得保留舊檔裡的 PAT；還原的鍵數檢查與「多了不認得的鍵就停」都要改。

## More Information

* 需求與驗收條件：原 repo 的 PRD `2026-12-09-encrypted-secrets-backup`。
* 現況規格：原 repo 的 `shared-components.md`〈機密目錄的加密備份〉（沒有搬過來）；PAT 的現況見 [`../spec/ci-runner.zh-TW.md`](../spec/ci-runner.zh-TW.md)〈GitHub 憑證放在哪裡〉。
* 操作步驟：原 repo 的部署 runbook〈搬走或排查機密目錄〉（沒有搬過來）；PAT 見 [`../operations/runner-pool.zh-TW.md`](../operations/runner-pool.zh-TW.md)〈換 token〉。
* 這份推翻的「機密不進版控」原本寫在 README 與 `.rulesync/rules/overview.md`，沒有對應的 ADR。#61 的 Alloy 決策改用之後的編號。
