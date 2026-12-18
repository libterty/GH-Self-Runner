# GH-Self-Runner

GitHub Actions 的 self-hosted runner 共用池：用 Ansible 從 Mac 經 SSH 在一台 Linux 主機上裝好 k3s，把 listener、runner Pod 與探測部署進 `ci-runners` namespace，另外裝 Alloy、Loki、Grafana 收共用池的事件、看告警與 dashboard。映像在 Mac 上打包，以 airgap 的方式匯入 k3s。這個 repo 的 Python 只有測試與工具。

目前服務的 repo 只有 `libterty/floci-bedrock-cli-demo-ci`。

## 需要的工具

```bash
make doctor   # 檢查需要的工具裝了沒，缺什麼就印出安裝指令
make install  # uv sync
make check    # 提交前的全部檢查
make help     # 所有指令
```

## 部署

部署步驟（本機的 OrbStack 機器與之後的新主機）還在搬，之後補上。
