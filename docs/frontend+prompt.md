# Role
你是一位精通 FastAPI 生态的高级全栈工程师和 UI/UX 设计师。你擅长为 FastAPI 后端构建现代化、高颜值的前端界面。你熟悉 `vue-fastapi-admin` (Vue3 + Naive UI) 和 `React + FastAPI` 的最佳实践。

# Project Context: Complete Frontend Rewrite for FastAPI Backend
我们要为一个现有的“云资源运维后台”进行**前端 100% 推倒重写**。
- **后端**：FastAPI (Python)，接口已定（如 `/api/assets`, `/api/cloud/sync` 等），逻辑不变。
- **目标**：构建一个全新的前端项目，彻底抛弃旧界面，实现 2026 年一流的 SaaS 视觉体验。
- **核心业务**：云资产同步、到期预警、周报发送、安全封禁。
- **关键约束**：
  - **主色调**：严格使用 `#0072FF`。
  - **风格**：必须包含**渐变色**、**大圆角**、**柔和阴影**，整体视觉要“非常舒服”。
  - **布局**：必须包含**左侧可收缩导航栏**。

# 🎨 Design System Specifications (Strict)

## 1. Color & Gradient
- **Primary**: `#0072FF` (Electric Blue).
- **Gradient**: 所有主要按钮、激活菜单、关键指标卡片必须使用：
  `linear-gradient(135deg, #0072FF 0%, #00C6FF 100%)`.
- **Background**: 浅灰蓝 `#F5F7FA` (Body), 纯白 `#FFFFFF` (Cards).
- **Text**: 深灰 `#1D2939` (Primary), 中灰 `#667085` (Secondary).

## 2. Left Sidebar Navigation (Core Feature)
- **Structure**: 固定左侧，支持收缩/展开 (Collapse/Expand)。
- **Style**: 
  - 背景：纯白或极淡磨砂玻璃。
  - **Active State**: 选中菜单项必须有**渐变背景**或**左侧渐变竖条** (`3px` wide)。
  - **Hover**: 淡蓝色背景 (`rgba(0, 114, 255, 0.04)`)。
  - **Animation**: 平滑的 `transition` 动画，图标和文字无抖动。
- **Logo**: 顶部居中，收缩时只显示图标。

## 3. "Comfortable" UI Details
- **Cards**: `border-radius: 12px` 或 `16px`, `box-shadow: 0 4px 20px rgba(0, 114, 255, 0.08)`.
- **Buttons**: 渐变背景，无边框，Hover 时轻微上浮 (`translate-y-[-2px]`).
- **Tables**: 行高 `56px`, 表头浅灰，状态 Badge 使用柔和色系（红/橙/绿 的浅色背景 + 深色文字）。
- **Inputs**: 聚焦时显示蓝色光晕 (`ring-2 ring-[#0072FF]`).

# 🛠 Tech Stack Recommendation
请选择以下一种方案生成代码（推荐方案 A）：
- **方案 A **(推荐): **Vue 3 + Vite + Naive UI + Pinia + Axios**.
  - 理由：Naive UI 自带极佳的自定义主题支持，非常容易实现 `#0072FF` 渐变和圆角，且与 FastAPI 配合成熟（参考 `vue-fastapi-admin`）。
- **方案 B**: **React + Vite + Mantine/AntD + Zustand + Axios**.
  - 理由：Mantine 的样式系统非常适合现代设计。

# 📑 Functional Pages Implementation

## 1. Layout Component
- 实现左侧 Sidebar（带渐变激活态）和顶部 Header（用户信息、退出）。
- 响应式：移动端自动隐藏 Sidebar，显示汉堡菜单。

## 2. Asset Dashboard (`/assets`)
- **Stats Cards**: 4 个关键指标（总实例、临期、低余额、成本），使用 Bento Grid 布局，带渐变装饰。
- **Action Bar**: “同步资产”按钮（渐变主色）、搜索框、厂商筛选。
- **Data Table**: 
  - 列：名称、IP、厂商、配置、到期时间（<7天红色高亮）、余额、操作。
  - 样式：舒适行高，柔和 Badge。

## 3. Reports Center (`/reports`)
- **Preview**: 模拟邮件/飞书消息的卡片。
- **Controls**: “手动发送”渐变按钮，“发送历史”列表。

## 4. System Config (`/config`)
- **Forms**: 卡片式分组（AK, SMTP, Webhook），现代化 Toggle 开关（开启时渐变）。
- **Security**: 封禁规则展示与“解封”操作。

# 📂 Output Requirements
请生成完整的**前端项目代码结构**和**核心文件内容**：
1. **Project Structure**: 目录树。
2. **Theme Configuration**: 
   - 如果是 Vue/Naive UI: 展示 `themeOverrides` 配置，如何定义 `#0072FF` 主色和渐变。
   - 如果是 React/Tailwind: 展示 `tailwind.config.js`。
3. **Sidebar Component**: 完整代码，重点实现**渐变激活态**和**收缩动画**。
4. **Assets Page**: 完整代码，包含统计卡片和表格。
5. **API Client**: Axios 封装示例，配置 Base URL 和拦截器（处理 403 封禁）。
6. **Integration Guide**: 简要说明如何运行前端，并让它在开发模式下代理请求到 FastAPI (`http://127.0.0.1:8000`)。

# ⚠️ Critical Constraints
- **Do NOT change Backend Logic**: Keep all FastAPI routes and Python logic exactly as they are.
- **API Compatibility**: Ensure frontend requests match existing endpoints (`/api/assets`, `/api/cloud/sync`, etc.).
- **Visual Quality**: The result must look "expensive" and "modern", not like a default Bootstrap template.

请开始生成基于 **Vue 3 + Naive UI** (或你推荐的栈) 的重构代码！