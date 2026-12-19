---
name: zh-tw-translation
description: >-
  Write and edit the Traditional Chinese (Taiwan) translation of a doc, the
  `page.zh-TW.md` next to an English page: which terms to use, what never to
  translate, how links, anchors and headings line up with the English page, and
  how to make the Chinese read like a Taiwanese engineer wrote it instead of a
  machine translation. Use whenever you create or change a `.zh-TW.md` page,
  including the translation step of align-spec, prd-to-spec, adr-madr and
  runbook, and when the user says the Chinese "sounds like AI", "reads like a
  translation", "is too wordy" or "is hard to follow". Not for English text,
  code, commands or commit messages, and not for PRDs (English only).
---
# Writing the zh-TW translation

The English page is canonical. `page.zh-TW.md` is its Traditional Chinese (Taiwan) translation and says **the same things, no more and no less**. The reader wants to read it once and know what to do; a sentence that is correct word by word but makes them stop and reparse is a failure.

The pairing rules the checks enforce are in `docs/contributing/documentation.md` (heading "Keep both languages in step"). This skill covers how to write the Chinese side.

The Chinese examples below are the only Chinese allowed under `.rulesync/`.

## Rules for a `.zh-TW.md` page

### Same change, same structure

- **Change the translation in the same change as the English page**, and rename or delete the two files together. `make docs-check` fails when only one side changed.
- **Headings match the English page one to one**: the same number of headings at each level, in the same order, each one translating the English heading. Do not merge, split, add or drop sections.
- The same number of fenced code blocks, the same image targets, the same planned tags, and the same frontmatter machine fields.
- The first line (after the frontmatter, if any) is the switch line: `[English](./page.md) | **繁體中文**`.

### Terms come from the glossary

- Use the Chinese names in the translation table of `docs/concepts/glossary.md` (heading "Translation table"). Terms marked "kept in English" stay in English in Chinese text: runner, scale set, listener, PAT, dry-run.
- One name per thing across the page. When a term is not in the table and the page needs it, add it to the glossary (both languages) in the same change rather than inventing a local name.

### What is never translated

- Code blocks, inline code, commands, paths, file names, variable names, identifiers, Kubernetes object names, log messages and UI labels quoted from a tool.
- Frontmatter machine fields: keys, and the values of `status` and `date` (and in ADRs `decision-makers`, `consulted`, `informed`). In an ADR translation, `outcome` and `notes` are translated.
- Planned tags: `` `[planned: YYYY-MM-DD-slug]` `` stays exactly as in the English page, in the same place.
- MADR `##` headings in ADRs stay English.
- Link targets that are URLs.

### Links and anchors

- Link the `.zh-TW.md` page wherever one exists: `[部署](./deploy.zh-TW.md)`, not `./deploy.md`. English-only files (PRDs, `LICENSE`, templates, `.github/`) are linked as they are.
- **An anchor is computed from the target page's own headings.** A link into a zh-TW page uses the slug of the Chinese heading (GitHub keeps CJK characters and drops punctuation): `./glossary.zh-TW.md#主機`, not `#host`.
- When you change a heading, fix every link to it in the same change. `python3 scripts/docs_i18n.py links` reports broken anchors.

### Images

Images in `docs/images/` are shared by both languages and their text is English. Translate only the alt text.

## Writing natural Taiwanese Chinese

Translate meaning, not words. Read the English sentence, decide what it says, then write the sentence a Taiwanese engineer would write to a colleague: neutral and plain, conversational but not casual, no flattery, no sales tone. Then check every fact is still there.

### Process

1. **Check the facts first.** Every number, time, threshold and rule must match the English page. Never add a number or a rule to make a sentence feel complete.
2. **Mark the problems** below, worst first. Also look at the shape of paragraphs: every paragraph with three points, or every paragraph ending the same way, is the same problem at a larger scale.
3. **Rewrite.** Keep every claim. You may shorten, merge or split sentences, but the information stays. Add nothing the English page does not say.
4. **Read it aloud.** Where does it still sound like a machine? Which sentence makes you stop? Then look specifically for the five most common leftovers: 「不是…而是」, a closing punchline, em dashes, groups of three, bold labels.
5. **Normative words and numbers keep their strength.** MUST is 「必須」or「不得」, SHOULD is 「應」, MAY is 「可以」. Never weaken a rule, strengthen it, or turn a rule into a description. 「遇到沒見過的值不得當成錯誤」must not become「不要因此出錯」.

When you are not sure what a sentence means, do not guess; ask.

### A. Translationese and Chinese word order

**1. An abstract noun phrase as the subject.** English puts a noun phrase first and comments on it; Chinese says who does what, cause before effect.
- 改前：留白跟忘了填，在檔案裡看不出差別。
- 改後：系統分不出是故意留白還是忘了填，所以上傳後請看結果檔，確認哪些欄位變成空的。

**2. Condition or reason placed after, or clauses joined only by a comma.** Chinese says 「如果 A，就 B」「因為 A，所以 B」.
- 改前：測試資料庫是共用的，不能在測試裡清空資料表。
- 改後：測試資料庫是大家共用的，所以測試裡不能清空資料表：一清空，別人跑到一半的測試也會跟著失敗。

**3. Passive voice.** Chinese rarely uses the passive, and 「被」 mostly marks something bad. Say who does what.
- 改前：該設定會被系統讀取並被用來決定是否進行重試。
- 改後：系統讀這個設定，決定要不要自動重試。

**4. Literal prepositions.** 「進行」「對……進行」「作為」「基於」「透過……的方式」「針對」 are usually perform, conduct, as, based on, via. Drop them.
- 改前：我們將對資料庫進行查詢的動作，基於查詢的結果來作為判斷依據。
- 改後：先查資料庫，再看結果判斷。

**5. Chains of 「的」 and unclear 「其」「它」「該」.** These come from English possessives and it/its.
- 改前：該工具的設定檔的路徑的格式需符合其規範。
- 改後：設定檔的路徑要照工具規定的格式寫。

**6. Written from inside the system.** Say what the reader will see; an example beats a rule.
- 改前：群組裡可以有發送者自己，通知時會跳過。
- 改後：把 A、B、C 放進同一組：A 發訊息時通知 B、C，B 發時通知 A、C，不會通知到自己。

**7. A rule without its consequence, which readers take literally.**
- 改前：只想改一格，其他格照原樣留著。
- 改後：**留白會清空，不會保留舊值。** 所以只想改一格時，其他格也要照原本的內容填著，不能留白。

### B. Build-up instead of statement

**8. 「不是 A，而是 B」.** It denies something nobody said so the second half sounds bigger. Keep it only when it corrects a real misreading.
- 改前：這不只是一個工具，更是團隊協作的基石。
- 改後：團隊用這個工具同步進度。

**9. Closing punchlines and one-sentence paragraphs** such as 「這才是真正的關鍵。」. Delete the repeated sentence.

**10. Staged openers**: 讓我們來看看、以下將為您介紹、首先我們需要了解、說實話、重點來了. Just say it.

**11. Arguing with objections nobody raised**: 這並不是說……、需要澄清的是、有人可能會認為……但. Delete; keep any real claim inside.

**12. Deep-sounding filler**: 歸根究柢、本質上、核心在於、底層邏輯、閉環、抓手. Replace with the concrete claim.

### C. Rhythm by rule

**13. Forced groups of three** such as 「高效、穩定、可靠」. Each item must mean something different; otherwise merge them.

**14. Three things in one sentence.**
- 改前：清理腳本會刪掉超過 30 天的備份，加 `--yes` 等於執行的當下就刪，沒有人能在刪除前再看一次，正式環境一律不加 `--yes`。
- 改後：清理腳本會刪掉超過 30 天的備份；加了 `--yes`，一執行就刪，沒有人能先檢查。所以正式環境一律不加 `--yes`。

**15. Em dashes (——).** Do not join clauses with them; use 。，：or parentheses, or rewrite. Dashes inside code, commands and paths stay. The `Step N —` headings keep the English page's dash.

**16. Stacked hedges** (可能、或許、某種程度上). Keep one only where the source is really uncertain. Hedges that are part of a rule or a field definition stay.

### D. Wording and inflation

**17. AI words**: 賦能、助力、打造、深度、全面、無縫、至關重要、不可或缺、致力於、值得一提的是、此外、總而言之、綜上所述、扮演著重要的角色. Replace with concrete verbs and facts, or delete.

**18. Filler and emphasis words**: 等於、也就是說、沒有例外、以確保、相關的.
- 改前：「預覽模式」不受這個設定影響：設成什麼都一樣只顯示結果、不寫入磁碟。
- 改後：預覽模式不看這個設定，一律只顯示結果，不寫磁碟。

**19. Inflated significance**: 標誌著、里程碑、革命性、一站式、最佳實踐、業界領先. Say what happened.

### E. Layout and leftovers

**20. Bold as decoration.** Bold only what the English page bolds.

**21. Chat leftovers**: 希望這對你有幫助、如有任何問題歡迎隨時詢問、以下是……的內容. Delete.

**22. Describing the previous version.** 「這個改成了……」「原本是……現在是……」 belong only in changelogs and migration notes.

### F. Taiwan usage and punctuation

- Use Taiwan terms: 資料（not 數據 for data）、資料庫、軟體、網路、程式、設定（not 配置）、預設（not 默認）、支援（not 支持）、品質（not 質量）、訊息（not 信息）、專案（not 項目 for project）、檔案（not 文件 for file）.
- Full-width Chinese punctuation (，。：；「」), quotes 「」 and 『』, never “”.
- A half-width space between Chinese and English words or numbers, unless the page already follows another convention.
- Numbers, field names and code stay in their original form, in backticks where the English page uses them.

## Checklist

- [ ] Changed in the same change as the English page; headings match one to one
- [ ] Same code blocks, image targets, planned tags and frontmatter machine fields as the English page
- [ ] Switch line on the first line
- [ ] Terms follow the glossary's translation table; one name per thing
- [ ] Code, commands, paths, identifiers, tags and machine fields untranslated
- [ ] Links point to `.zh-TW.md` pages where they exist, with anchors from the Chinese headings
- [ ] No fact added or dropped; MUST and numbers kept at the same strength
- [ ] None of the five common leftovers: 「不是…而是」, closing punchline, em dash, forced three, bold labels
- [ ] `python3 scripts/docs_i18n.py check` and `python3 scripts/docs_i18n.py links` pass

## Source

The structure and categories B to E extend the humanizer skill (Wikipedia "Signs of AI writing", WikiProject AI Cleanup); category A (translationese) and F (Taiwan usage) were added for Chinese.
