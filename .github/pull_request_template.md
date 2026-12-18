<!--
標題：<type>(<scope>): <subject>，有票號時加在最前面：<票號>: <type>(<scope>): <subject>
英文、祈使句、不加句號。格式見 generate-pr-message skill。
-->

## 關聯

<!-- 票號、PRD、相關 PR。沒有就寫「無」。 -->

## 改了什麼

<!-- 第一行一句話講這支 PR 做什麼。變更複雜時，後面再補 reviewer 需要知道的細節。 -->

## 怎麼驗證的

<!-- 實際跑過的指令與結果。只有部署後才驗得到的（權限、外部服務、冷啟動），寫明驗了沒有。 -->

- [ ] 本機 `make check` 通過
- [ ] 單元測試
- [ ] 需要部署後才驗得到的項目已列在「需要注意」，merge 部署後補驗

## 需要注意

<!-- 主機路徑的變動、inventory 新的必填值、合併後要重跑哪支 playbook（bundle.yml、deploy_k3s.yml、deploy_observability.yml、deploy_runner.yml 或 site.yml）、被服務的 repo 會讀的值（scale set 名稱、runner Pod 的環境變數、examples/consumer-workflows/ 的範本）有沒有變。沒有就寫「無」。 -->
