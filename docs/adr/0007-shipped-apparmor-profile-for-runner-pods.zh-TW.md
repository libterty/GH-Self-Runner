---
status: "accepted"
date: 2026-12-22
outcome: "有 AppArmor 的主機上，runner Pod 用本 repo 提供、部署時載入的 Localhost AppArmor 設定檔 gh-self-runner-runner；部署依主機自動偵測 AppArmor，不設 inventory 開關，其他工作負載的 Pod 都不受影響。"
notes: "這個設定檔是 containerd 預設設定檔的複本，只改了 signal 規則一處，所以有 AppArmor 的主機每次 k3s 換版本都要跟 containerd 的規則比對，共用叢集由別人升級也一樣；這類主機第一次部署時會先套用 admission，再重建 listener，舊 listener 建的 Pod 會被擋下，直到它被換掉；主機上多一個 /etc/apparmor.d/ 底下的檔案與一份載入核心的設定檔。"
---
[English](./0007-shipped-apparmor-profile-for-runner-pods.md) | **繁體中文**

# 有 AppArmor 的主機上，runner Pod 改用 repo 提供、部署時偵測的 Localhost 設定檔，不用 containerd 的預設設定檔

## Context and Problem Statement

主機的核心有 AppArmor 時，containerd 會對沒寫 `appArmorProfile` 的容器套用它的預設設定檔，而 runner Pod 都沒寫。Ubuntu 26.04 上容器的標籤是疊加的（`cri-containerd.apparmor.d//&unconfined (enforce)`），那份預設設定檔不准程序對自己的子程序送信號。2026-12-22 在原生 amd64 的 Ubuntu 26.04.1 主機上量測（核心 `7.0.0-43-generic`、k3s `v1.37.3+k3s1`、`v0.4.1`）：隔離的自我檢查 16 項通過 15 項，唯一失敗的是「Can kill its own child process」，而且兩次都失敗（[#50](https://github.com/libterty/GH-Self-Runner/issues/50)）。同一台主機上更早的共用池，用同樣規則的 Localhost 設定檔，這一項是通過的。這一項沒過，共用池就不能服務這類主機上的 repo。

先前的決定是共用池完全不用 AppArmor，因為不是每個核心都有，而每個核心都有 seccomp。核心沒有 AppArmor 的環境（例如 OrbStack）這個理由仍然成立。但在有 AppArmor 的主機上不成立，因為不管共用池要不要，containerd 都會套用它的預設設定檔。

要決定的是：有 AppArmor 的主機上，runner Pod 怎麼拿到 AppArmor 設定檔，而且不影響節點上其他的 Pod。

## Decision Drivers

* 有 AppArmor 的主機上，隔離的自我檢查 16 項全部通過。
* 沒有 AppArmor 的主機維持原樣，不設任何設定檔。
* 節點上其他的 Pod 不受影響，包括本 repo 不擁有的共用叢集。
* runner Pod 在 Pod Security `restricted` 下仍然會被准入。
* 設定檔的改動要看得見：k3s 升級必須導向一次比對，不能悄悄地跟 containerd 不一致。

## Considered Options

* 提供 Localhost 設定檔，有 AppArmor 的主機上才設在 runner Pod 上，部署時自動偵測
* 在 runner Pod 上設 `appArmorProfile: Unconfined`
* 改 containerd 或 k3s 的預設設定檔
* 宣告不支援有 AppArmor 的主機

## Decision Outcome

選擇的方案：「提供 Localhost 設定檔，有 AppArmor 的主機上才設在 runner Pod 上，部署時自動偵測」，因為它是唯一能修好 kill 子程序這一項、而且只動 runner Pod 的方案，同時在共用池會跑的每種核心上都能用。

* 設定檔 `gh-self-runner-runner` 放在 `roles/github_runner/files/gh-self-runner-runner.apparmor`，安裝成 `/etc/apparmor.d/gh-self-runner-runner`（root、`0644`）。它的規則是 containerd 的預設設定檔（v2.3.7 的 `contrib/apparmor/template.go`，加上 `abi <abi/3.0>,`），只改一處：五條限定 peer 的 `signal` 規則合成一條不限 peer 的 `signal (send,receive),`。
* 部署依主機判斷：`/sys/kernel/security/lsm` 列有 `apparmor`，而且 `/sys/kernel/security/apparmor/profiles` 存在，就算有 AppArmor。不設 inventory 開關，也不用環境變數；結果寫進 listener 設定的 `appArmorProfile`。
* admission 依主機決定。有 AppArmor 的主機上，listener 建的 Pod 必須在 Pod 層設定這個設定檔，容器不能設；沒有 AppArmor 的主機上，Pod 與容器都不能設 `appArmorProfile`。兩種情況下，listener 建的 Pod 都不能帶以 `container.apparmor.security.beta.kubernetes.io/` 開頭的 annotation，當作縱深防禦。
* 有 AppArmor 卻沒有 `apparmor_parser` 的主機，部署在改動任何東西之前就停下來。
* 移除共用池時，卸載這份設定檔並刪除檔案。

### Consequences

* Good: 預期量測的主機上 kill 子程序這一項會通過，但要等部署在那台主機上跑過才算驗證（見 Confirmation）。沒有 AppArmor 的主機不變；節點上其他的 Pod 不受影響。
* Bad: 這份設定檔是某個時間點的 containerd 預設設定檔的複本。有 AppArmor 的主機上，每次 k3s 換版本，包括共用叢集由別人升級，都要比對 containerd 的規則，並重跑自我檢查。containerd 之後新加的限制，在有人做這件事之前不會出現在 runner Pod 上，而自我檢查抓不到。步驟見 [主機的 k3s 變更之後](../operations/runner-pool.zh-TW.md#主機的-k3s-變更之後)。
* Bad: 有 AppArmor 的主機第一次部署時，新的 admission 規則會在重建 listener 之前套用。舊 listener 建的 Pod 沒有設定檔，會被擋下並重試，直到新的 listener 跑起來。這個代價接受：部署時選沒有 job 在跑的時段。
* Bad: 主機上多一個檔案 `/etc/apparmor.d/gh-self-runner-runner`，核心裡也多一份載入的設定檔。重開機時會從檔案重新載入；有人把它卸載了，runner Pod 就起不來，直到再部署一次。
* Bad: listener 設定多了一個鍵，認得這個鍵的工具映像也要一起建。跳過 `make deploy-bundle` 的部署會留下舊的 listener，它不認得這個鍵，會 crash-loop。
* Bad: 有 AppArmor 的主機需要 `apparmor` 套件，它提供 `apparmor_parser`。

### Confirmation

有 AppArmor 的主機上，`make deploy-runner` 之後跑的隔離自我檢查必須是 `0 failed`。Go 與樣板測試，以及 admission 測試，會檢查渲染出來的 Pod、admission 規則與設定檔的規則，項目見 [PRD](../prd/__ARCHIVED__/2026-12-22-apparmor-profile-for-runner-pods.md)。

## Pros and Cons of the Options

### 提供 Localhost 設定檔，部署時自動偵測（選這個）

* Good: 只動 runner Pod，量測到的失敗在量測的主機上修好了。
* Good: 沒有 AppArmor 的主機完全不設定檔。
* Bad: 有 AppArmor 的主機上，每次 k3s 換版本都要跟 containerd 的規則比對。

### 設 `appArmorProfile: Unconfined`

* Good: 不用維護設定檔，kill 子程序這一項會通過。
* Bad: Pod Security `restricted` 不准 `Unconfined`，admission 就得為 runner Pod 開例外。
* Bad: Pod 會在沒有 AppArmor 限制的情況下跑，少了敏感的 `/proc` 與 `/sys` 路徑的限制，而這正是 AppArmor 這一層唯一加的東西。

### 改 containerd 或 k3s 的預設設定檔

* Good: 一次改動涵蓋節點上所有的 Pod，不需要逐個 Pod 設定。
* Bad: 節點上每個 Pod 都會受影響，包括本 repo 不擁有的共用叢集的工作負載。

### 宣告不支援有 AppArmor 的主機

* Good: 不用設定檔，k3s 升級時也沒有東西要維護。
* Bad: 量測的主機上共用池無法服務 repo，每台有 AppArmor 的主機部署都得停下來。

## More Information

* [PRD：有 AppArmor 的主機上為 runner Pod 提供 AppArmor 設定檔](../prd/__ARCHIVED__/2026-12-22-apparmor-profile-for-runner-pods.md)（PRD 只有英文）
* 規格中的 [runner Pod 的 AppArmor 設定檔](../spec/ci-runner.zh-TW.md#runner-pod-的-apparmor-設定檔)，描述系統現在怎麼運作
* [#50](https://github.com/libterty/GH-Self-Runner/issues/50)，量測結果與還沒做的 Ubuntu 24.04 檢查都在那裡
