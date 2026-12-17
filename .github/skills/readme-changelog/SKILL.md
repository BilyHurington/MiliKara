---
name: readme-changelog
description: "Update MiliKara's README 改动摘要 whenever features or optimizations change. Use when updating README.md after code/UI changes: unified per-author batch headings with dates, newest first, and UI screenshots for every UI-visible change."
user-invocable: true
---

# README 改动摘要规范

Follow this rule whenever you update `README.md` after making changes that should be recorded in the changelog.

## 标题格式（所有批次必须统一）

`## 改动摘要` 下的每个批次都用同一格式的三级标题：

- Akira 的批次：`### Akira's PR 第XX批改动（YYYY-MM-DD）`
- Nagimagi 的批次：`### Nagimagi's PR 第XX批改动（YYYY-MM-DD）`

规则：

- `XX` 是两位数字、按作者各自独立递增：`第01批`、`第02批`……新增前先数该作者在 README 里已有的最大批次号，用下一个。
- 固定使用英文所有格 `'s`、全角括号 `（）`、日期 `YYYY-MM-DD`，不要写成 `（yyyy-mm-dd）` 或加逗号。
- 标题里不要写主题/功能名；主题放在该批次第一条/引言里，例如「本批为高音人声与只分离人声模式：」。
- `## 改动摘要` 下的批次按日期倒序排列（最新在最上面）；同一天时较新的推送在上。

## 内容写法

- 每条用 `- **短标题**（涉及文件或接口）：说明`，写清楚用户可见的行为与实现位置。
- 使用中文，保持简洁；不要改动旧批次的正文，只维护标题格式；新改动一律新增一个批次，不把内容塞进旧批次。

## 截图（UI 可见的改动必须加）

- 只要该批次包含**新功能或部分优化且用户能在界面上看到**（新页面、按钮、对话框、布局、交互行为、终端日志显示、视觉预设等），就在该批次列表下面加截图块：

```html
<details>
<summary>截图（N 张）</summary>

<p align="center">
  <img src="docs/images/changelog/<kebab-name>.png" alt="简短说明" width="560">
  <br>
  <sub>简短说明</sub>
</p>

</details>
```

- 图片保存到 `docs/images/changelog/`，文件名用小写 kebab-case 英文；`alt` 和 `<sub>` 用中文写清楚展示的界面。
- 必须是实际界面的截图（浏览器 / Playwright 截取当前应用的真实 UI），不要用示意图或假数据；对话框/卡片常用 `width="560"`，整页/大面板用 `width="720"`～`860`。
- 纯后端、重构、仅文档改动等没有 UI 可见变化的批次不需要截图块。
- 所有引用的图片必须真实存在于 `docs/images/changelog/`；新增截图后同步更新 `<summary>截图（N 张）</summary>` 的数量。

## 提交前检查

1. 新批次标题符合作者 + `第XX批改动（YYYY-MM-DD）` 的统一格式。
2. 批次说明准确列出改动。
3. 有 UI 可见变化时，该批次下面有真实截图块且图片存在。
4. 批次按日期倒序放在 `## 改动摘要` 下。
