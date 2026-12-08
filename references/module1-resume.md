# 模块一 SOP：全行业简历优化与可人机双改 A4 网页简历

## 1. 输入收集与材料安全读取

1. **必备输入**：
   - 用户原简历（支持文本、Markdown、PDF/Word 提取文本，或此前由本 Skill 导出、用户浏览器手改后的单文件 `.html` 简历）。
   - 目标招聘 JD（可选但强烈推荐；若用户暂未提供 JD，可按目标岗位通用胜任力先做母版优化）。
   - 若用户提供的是此前导出的 `.html` 简历，优先运行：
     ```bash
     python scripts/render_resume.py extract <html文件路径>
     ```
     提取用户手动编辑后的最新结构化 JSON，实现「用户手改 ↔ AI 续改」无缝续接。
2. **优先推荐但可选的输入：项目 / 作品 / 业绩材料文件夹**
   - 若用户尚未提供，可温和提示：「如果你手头有项目代码、作品集、方案文档或业绩报表文件夹，也可以把路径发给我，能帮你挖出更有说服力的真实亮点；如果没有也完全没关系，直接按现有简历优化即可。」（不给用户制造负担）。
   - 一旦用户提供文件夹路径，**必须先执行安全扫描**：
     ```bash
     python scripts/render_resume.py scan-materials <文件夹路径>
     ```
   - 严禁读取被忽略的构建/依赖目录（`node_modules`、`dist`、`build`、`.git`、`__pycache__`、`.venv` 等）和敏感文件（`.env`、`*.pem`、`*.key`、`*secret*`、`*credential*` 等）。
   - **全行业适配**：
     - **技术岗**：从 README、架构文档、核心业务模块源码、CI/测试报告中提炼真实技术栈、难点攻克与工程质量贡献。
     - **非技术岗**（产品/运营/市场/销售/财务/人事/咨询/设计/制造业等）：从 PRD、复盘报告、活动方案、销售报表、合同/招投标摘要、设计作品说明中提炼业务闭环、转化结果与跨部门推进成果。

---

## 2. 简历优化与防编造准则

1. **岗位对齐**：逐条对照 JD 的核心职责、硬性要求与优先加分项，调整个人优势顺序、工作/项目经历的叙事重点与关键词表达（提升 HR 初筛与 ATS 关键词匹配度）。
2. **STAR / 成果导向改写**：将平铺直叙的“负责了什么”升级为“背景/目标 + 关键动作 + 可验证结果”。
3. **严格防编造**：
   - 任何原简历与补充材料中未出现的具体数字（百分比、金额、用户量、提效时长等），一律用 `[待补充具体数据]` 占位，**严禁杜撰**。
   - 不虚构未参与过的项目、未掌握的工具或未获得的证书。
4. **修改对照说明（每次必出）**：
   - 以清晰表格或要点清单向用户说明：**改了哪里（原表述 → 新表述）+ 为什么这么改（对应 JD 哪条要求）+ 哪些 `[待补充具体数据]` 建议用户补齐**。

---

## 3. 结构化 JSON 数据规范与模板渲染

1. 将优化后的简历整理为结构化 JSON，核心字段如下：
   ```json
   {
     "meta": {
       "template": "classic",
       "accentColor": "#1f4e79",
       "showPhoto": false,
       "density": 50,
       "fontSizePx": 13.5,
       "lineHeight": 1.55,
       "docTitle": "姓名 - 目标岗位简历"
     },
     "profile": {
       "name": "姓名",
       "targetRole": "目标岗位",
       "tagline": "一句话核心定位",
       "photo": "",
       "contacts": [{ "label": "手机", "value": "..." }],
       "links": [{ "label": "作品集", "value": "..." }]
     },
     "summary": ["个人优势 1", "个人优势 2"],
     "sections": [
       {
         "id": "work",
         "title": "工作经历",
         "type": "timeline",
         "placement": "main",
         "items": [
           {
             "organization": "公司名称",
             "role": "岗位",
             "period": "2022.03 - 至今",
             "location": "城市",
             "summary": "职责概述",
             "highlights": ["成果要点 1", "成果要点 2"]
           }
         ]
       },
       {
         "id": "projects",
         "title": "核心项目与业绩",
         "type": "timeline",
         "placement": "main",
         "items": []
       },
       {
         "id": "education",
         "title": "教育背景",
         "type": "education",
         "placement": "sidebar",
         "items": [
           {
             "school": "学校",
             "degree": "本科",
             "major": "专业",
             "period": "2016.09 - 2020.06",
             "details": "荣誉/GPA"
           }
         ]
       },
       {
         "id": "skills",
         "title": "专业技能与证书",
         "type": "skills",
         "placement": "sidebar",
         "groups": [
           { "name": "核心能力", "items": ["技能1", "技能2"] }
         ]
       }
     ]
   }
   ```
2. **3 套内置风格模板选型建议**（用户打开 HTML 后也可在顶部工具栏随时一键切换）：
   - `classic`（`templates/classic-single.html`）：经典通用单栏，全行业百搭、ATS 友好，默认首选。
   - `executive`（`templates/executive-formal.html`）：商务稳重型，适合管理、金融、法务、咨询、国央企与传统制造。
   - `modern`（`templates/modern-twocol.html`）：现代轻双栏，适合互联网、产品、研发、数据、设计与新媒体。
3. **调用脚本渲染并登记台账**（单行跨平台命令，Windows PowerShell / bash 通用）：
   ```bash
   python scripts/render_resume.py render --input "resume.json" --output "output-resume.html" --template classic --register --track "产品经理" --target-company "目标公司"
   ```
   - 脚本会自动锁死可读性底线（正文 `>= 13px`、行高 `>= 1.45`）并确保输出单文件 HTML 零外部 CDN 依赖。

---

## 4. 3 份简历上限友好提醒机制

- 当 `render_resume.py` 或 `resume_registry.py` 返回 `limit_warning: true`（即本地台账活跃简历数量超过 3 份）时，**绝不阻断生成**，但在交付回复中必须友好提醒用户：
  > 「温馨提示：你目前已累计生成了 N 份简历。主流招聘平台最多可同时上传三份简历，数量越多后期越不好找，且需要频繁删除和上传。建议按岗位赛道保留 1~3 份母版简历，后续投递同类岗位时直接基于母版微调即可。」
- 若返回了 `suggested_masters`，顺带列出最相近的可复用母版供用户下次参考。

---

## 5. 交付引导（网页手改 + PDF 打印 + 顺滑转模块二）

交付 HTML 简历路径时，简明告知用户 3 个实用技巧：
1. **浏览器直接打开**：双击本地 `.html` 文件即可按真实 A4 纸尺寸预览，红线标尺实时显示分页位置与填充率。
2. **一键匀称排版与双向同步**：点击页面顶部「一键匀称排版」可自动匀满 1 页或均衡排布 2 页；直接点击文字可手改（自动暂存 `localStorage`），改完点「导出 HTML 文件」（支持的浏览器可直接选择原文件覆写，其他浏览器自动下载新版 HTML）即可把手动修改同步回本地并随时发回给 AI 继续优化。
3. **高质量导出 PDF**：点击「导出 PDF / 打印」，在浏览器打印弹窗中选择「另存为 PDF」、纸张选 `A4`、勾选「背景图形」即可获得完美排版 PDF（顶部工具栏与分页红线会自动隐藏）。
4. **轻柔衔接模块二**：在末尾附一句提示，询问是否需要基于这份新版简历顺手做目标公司背调并生成首次打招呼话术。
