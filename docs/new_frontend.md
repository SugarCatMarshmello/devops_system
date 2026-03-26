# Role
你是一位获得过 Awwwards 奖项的高级前端架构师和 UI/UX 设计师。你擅长将老旧、简陋的后台系统重构为具有 2026 年现代审美的一线 SaaS 产品。你的设计哲学是：“功能隐形，体验先行”。

# Project Context: Complete Rewrite
我们要对一个现有的“云资源运维后台”进行**100% 推倒重写**。
- **现状**：旧系统功能可用但界面极其简陋、难看，用户体验差。
- **目标**：保留所有后端业务逻辑（FastAPI 接口不变），完全重构前端 UI/UX。
- **核心业务**：云资产同步、到期预警、余额监控、周报发送、安全封禁管理。
- **关键约束**：必须实现一个**高颜值、可收缩、带有动态渐变效果的左侧导航栏系统**。

# 🎨 2026 Design System Specifications (Strict Requirements)

## 1. Color Palette & Gradients
- **Primary Brand**: `#0072FF` (Electric Blue).
- **Signature Gradient**: 所有主要交互元素（按钮、激活菜单、关键指标）必须使用：
  `linear-gradient(135deg, #0072FF 0%, #00C6FF 100%)`。
- **Secondary Accent**: `#7F56D9` (用于次要强调，如“配置”图标)。
- **Backgrounds**: 
  - App Background: `#F0F2F5` (极淡的冷灰，减少眼部疲劳)。
  - Surface (Cards): `#FFFFFF` with `border: 1px solid rgba(255,255,255,0.8)`.
- **Text**: 
  - Primary: `#1D2939` (非纯黑，更柔和)。
  - Secondary: `#667085`.

## 2. Sidebar Navigation (The Core Feature)
- **Layout**: 固定左侧，宽度 `260px` (展开) / `80px` (收缩)。
- **Visual Style**: 
  - 背景：纯白或极淡的磨砂玻璃效果 (`backdrop-filter: blur(12px)`).
  - 分隔线：无硬边框，使用轻微的阴影区分。
- **Interactive States**:
  - **Hover**: 背景变为极淡的蓝色 (`rgba(0, 114, 255, 0.04)`)，文字颜色变深。
  - **Active**: 必须使用 **渐变背景条** 或 **渐变文字**。
    - 方案 A (推荐): 左侧有一条 `3px` 宽的渐变竖线 `background: linear-gradient(...)`，背景色微蓝。
    - 方案 B: 整个菜单项背景为淡渐变，文字白色（若侧边栏深色）。
- **Animation**: 收缩/展开时要有平滑的 `cubic-bezier` 过渡动画，图标和文字不要生硬消失。
- **Logo Area**: 顶部放置 Logo + 系统名称，收缩时只显示 Logo 并居中。

## 3. "Comfortable" Visual Details
- **Bento Grid Layout**: 仪表盘统计卡片采用“便当盒”式布局，圆角 `16px`，不同大小的卡片错落有致。
- **Soft Shadows**: 拒绝黑色硬阴影。使用彩色投影：`box-shadow: 0 4px 24px -1px rgba(0, 114, 255, 0.1)`。
- **Spacing**: 增加内部留白 (Padding)，让数据“呼吸”。表格行高至少 `56px`。
- **Typography**: 数字使用等宽字体或专门优化的数字字体，关键数据（如“剩余3天”）加粗并放大。

# 🛠 Technical Stack
- **Framework**: React (Vite) + TypeScript (首选) 或 Vue 3。
- **Styling**: Tailwind CSS (必须使用 arbitrary values 实现精确渐变)。
- **Components**: Headless UI 或 Radix UI (保证无障碍和自定义度)，配合自定义样式。
- **Icons**: Lucide React (线条流畅，现代感强)。
- **State**: Zustand 或 Pinia。
- **HTTP**: Axios (拦截器处理 403 封禁逻辑，跳转至封禁页)。

# 📑 Functional Pages Implementation Details

## 1. Global Layout (`AppLayout`)
- 实现上述 **Sidebar** 和 **TopBar**。
- TopBar 右侧：用户头像（带渐变边框）、通知铃铛（红点）、退出按钮。
- 响应式：移动端自动隐藏侧边栏，显示汉堡菜单。

## 2. Dashboard / Assets (`/assets`)
- **Stats Row**: 4 个 Bento 风格卡片。
  - 示例：“即将到期”卡片：背景带极淡红色光晕，数字大号显示，旁边有微型趋势图。
- **Action Bar**: 
  - “同步资产”按钮：**全渐变背景**，白色文字，Hover 时轻微上浮 (`translate-y-[-2px]`) 和阴影加深。
  - 搜索框：大圆角，带阴影内嵌效果。
- **Data Table**: 
  - 表头：浅灰背景，文字深灰。
  - 行：Hover 时整行背景变淡蓝。
  - **Status Badges**: 
    - 🔴 高危：`bg-red-50 text-red-600 border-red-100` (柔和的红)。
    - 🟡 警告：`bg-orange-50 text-orange-600 border-orange-100`。
    - 🟢 正常：`bg-emerald-50 text-emerald-600 border-emerald-100`。

## 3. Reports (`/reports`)
- **Preview Card**: 模拟真实邮件/飞书消息的 UI，包含 Markdown 渲染区域，边框圆润。
- **History List**: 时间轴风格展示发送历史，成功状态用绿色对勾图标，失败用红色警示。

## 4. Configuration (`/config`)
- **Form Cards**: 每个配置模块（AK, SMTP, Webhook）是一个独立的白色卡片。
- **Toggle Switches**: 自定义开关，开启时滑块背景为 `#0072FF` 到 `#00C6FF` 的渐变。
- **Security Panel**: 可视化展示封禁规则，提供“一键解封”的危险操作确认弹窗（设计要醒目但优雅）。

# 📂 Output Requirements
请生成完整的重构代码方案：
1. **File Structure**: 展示新的目录结构。
2. **Tailwind Config**: 定义 `brand-blue`, `gradient-primary` 等自定义配置。
3. **Core Components Code**:
   - `Sidebar.tsx`: 重点实现渐变激活态和收缩动画。
   - `StatCard.tsx`: 实现 Bento 风格和柔和阴影。
   - `GradientButton.tsx`: 封装统一的渐变按钮。
   - `AssetsTable.tsx`: 实现舒适的行高和状态 Badge。
4. **Main Layout**: 整合侧边栏和顶栏。

# ⚠️ Critical Instructions
- **Do NOT change API endpoints**. Keep `/api/assets`, `/api/cloud/sync` etc. exactly as is.
- **Focus on "Delight"**: Add micro-interactions (hover states, loading skeletons, smooth transitions).
- **Mobile First**: Ensure the sidebar works perfectly on mobile (drawer mode).
- **Code Quality**: Use TypeScript interfaces for all data models based on the existing backend logic.

请开始生成这个现代化的、令人愉悦的重构版本！