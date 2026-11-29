"""视觉主题层（C 的私有资产，不碰后端）。

定位：Streamlit 原生样式是"能看"，答辩时需要的是"想点"。本模块用**纯 CSS**
把 Streamlit 的壳改造成一套深色玻璃视觉。

**为什么不堆动效**：这套样式最初对着 MagicUI 那批效果做（aurora 光斑、bento 网格、
shimmer 扫光、渐变标题），结果是"一眼惊艳、读起来累"——背景在呼吸、主按钮一直在
扫光、每页首屏四层装饰，内容还没读，眼睛先被抢走。现在只保留三样：一张玻璃卡、
一条渐变主按钮、一个等待卡进度条。**动效服务于"正在发生什么"，不做气氛。**

三条硬规矩（都在 ``docs/team/成员C.md`` 里）：

1. **不联网**。不引 Google Fonts、不引 CDN —— 演示断网时样式必须照常（验收第 5 条）。
   字体走系统栈，Windows 上落到「Segoe UI / 微软雅黑」，中英文都不缺字。
2. **只挂 data-testid 选择器**。``st-emotion-cache-xxxx`` 这类哈希类名会随版本变，
   挂上去下周就失效；``[data-testid="stSidebar"]`` 这种才是稳定钩子。
3. **动效可关**。所有动画都在 ``prefers-reduced-motion`` 下停掉，
   录屏时也不会因为动效抖动而糊。

配色只暴露深色一套：Streamlit **不支持运行期切主题**，原生控件（单选 / 开关 /
数据表格）的颜色来自 ``.streamlit/config.toml``，CSS 改不动。``PALETTE["light"]``
保留在这里当换皮的接口，但没有入口 —— 半套浅色（自己的卡片变白、原生控件还是黑）
比不切更难看。

用法::

    from interface import theme
    theme.inject(theme.current_mode())      # 在 set_page_config 之后立刻调用
"""

from __future__ import annotations

from string import Template

__all__ = ["PALETTE", "css", "current_mode", "inject", "palette", "set_mode"]

#: 两种配色。键名一致，只有取值不同 —— 组件层只认键名，不认具体色值。
PALETTE: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#06070E",
        "bg_soft": "#0A0D18",
        "panel": "rgba(255,255,255,0.045)",
        "panel_solid": "#0E1220",
        "border": "rgba(255,255,255,0.10)",
        "border_strong": "rgba(255,255,255,0.20)",
        "text": "#E9EEFA",
        "text_dim": "#9AA6BF",
        "text_faint": "#6B7891",
        "accent": "#8B5CF6",
        "accent2": "#22D3EE",
        "accent3": "#F472B6",
        "ok": "#34D399",
        "warn": "#FBBF24",
        "err": "#F87171",
        "ok_bg": "rgba(52,211,153,0.12)",
        "warn_bg": "rgba(251,191,36,0.12)",
        "err_bg": "rgba(248,113,113,0.13)",
        "accent_bg": "rgba(139,92,246,0.16)",
        "shadow": "0 18px 50px rgba(0,0,0,0.45)",
        "glow": "0 0 0 1px rgba(139,92,246,0.40), 0 0 30px rgba(139,92,246,0.28)",
        "code_bg": "rgba(0,0,0,0.38)",
        "input_bg": "rgba(255,255,255,0.05)",
        "aurora1": "rgba(124,92,255,0.50)",
        "aurora2": "rgba(34,211,238,0.30)",
        "aurora3": "rgba(244,114,182,0.24)",
        "grid_line": "rgba(255,255,255,0.045)",
        "sidebar_bg": "rgba(8,10,18,0.90)",
        "scrim": "rgba(255,255,255,0.06)",
    },
    "light": {
        "bg": "#F4F6FC",
        "bg_soft": "#FFFFFF",
        "panel": "rgba(255,255,255,0.80)",
        "panel_solid": "#FFFFFF",
        "border": "rgba(15,23,42,0.10)",
        "border_strong": "rgba(15,23,42,0.20)",
        "text": "#0F172A",
        "text_dim": "#54637D",
        "text_faint": "#8492A8",
        "accent": "#6D4AFF",
        "accent2": "#0891B2",
        "accent3": "#DB2777",
        "ok": "#059669",
        "warn": "#B45309",
        "err": "#DC2626",
        "ok_bg": "rgba(5,150,105,0.10)",
        "warn_bg": "rgba(180,83,9,0.10)",
        "err_bg": "rgba(220,38,38,0.10)",
        "accent_bg": "rgba(109,74,255,0.10)",
        "shadow": "0 14px 40px rgba(15,23,42,0.10)",
        "glow": "0 0 0 1px rgba(109,74,255,0.32), 0 0 24px rgba(109,74,255,0.18)",
        "code_bg": "rgba(15,23,42,0.05)",
        "input_bg": "rgba(255,255,255,0.92)",
        "aurora1": "rgba(124,92,255,0.20)",
        "aurora2": "rgba(34,211,238,0.16)",
        "aurora3": "rgba(244,114,182,0.14)",
        "grid_line": "rgba(15,23,42,0.05)",
        "sidebar_bg": "rgba(255,255,255,0.88)",
        "scrim": "rgba(15,23,42,0.04)",
    },
}

_DEFAULT_MODE = "dark"


def palette(mode: str | None = None) -> dict[str, str]:
    """取一套色板；未知模式回落默认，不抛异常（界面不该因为选错主题白屏）。"""
    return PALETTE.get(mode or _DEFAULT_MODE, PALETTE[_DEFAULT_MODE])


# ---------------------------------------------------------------- 会话态


def current_mode() -> str:
    """读当前配色。放到 session_state 是为了侧边栏开关切换后能保持。"""
    import streamlit as st

    mode = st.session_state.get("ui_mode", _DEFAULT_MODE)
    return mode if mode in PALETTE else _DEFAULT_MODE


def set_mode(mode: str) -> None:
    """写当前配色（侧边栏开关调用）。"""
    import streamlit as st

    st.session_state["ui_mode"] = mode if mode in PALETTE else _DEFAULT_MODE


# ---------------------------------------------------------------- CSS

_CSS = Template(
    """
<style>
/* ============ 设计变量 ============ */
:root {
  --bg: $bg;
  --bg-soft: $bg_soft;
  --panel: $panel;
  --panel-solid: $panel_solid;
  --border: $border;
  --border-strong: $border_strong;
  --text: $text;
  --text-dim: $text_dim;
  --text-faint: $text_faint;
  --accent: $accent;
  --accent2: $accent2;
  --accent3: $accent3;
  --ok: $ok;
  --warn: $warn;
  --err: $err;
  --ok-bg: $ok_bg;
  --warn-bg: $warn_bg;
  --err-bg: $err_bg;
  --accent-bg: $accent_bg;
  --shadow: $shadow;
  --glow: $glow;
  --code-bg: $code_bg;
  --input-bg: $input_bg;
  --grid-line: $grid_line;
  --scrim: $scrim;
  --radius: 16px;
  --font: "Inter", "Segoe UI Variable Text", "Segoe UI", "Microsoft YaHei UI",
          "Microsoft YaHei", "PingFang SC", system-ui, sans-serif;
  --mono: "JetBrains Mono", "Cascadia Code", "Consolas", "Courier New", monospace;
}

/* ============ 底色 ============ */
/* 只有一层极淡的顶部光，加一块纯底色。以前的 aurora 三光斑 + 64px 网格 + 26s
   呼吸动画，在深底上就是一层雾：内容还没读，眼睛先被背景拽走。 */
[data-testid="stAppViewContainer"] {
  background:
    radial-gradient(52% 34% at 50% 0%, rgba(139, 92, 246, 0.10), transparent 72%),
    var(--bg);
  color: var(--text);
  font-family: var(--font);
}

/* 内容层压在光斑之上 */
[data-testid="stAppViewContainer"] > section,
[data-testid="stAppViewContainer"] > div {
  position: relative;
  z-index: 1;
}

/* ============ 去掉原生 chrome ============ */
[data-testid="stHeader"] { background: transparent; }
#MainMenu, footer, [data-testid="stStatusWidget"] { visibility: hidden; }
/* 右上角的 Deploy 按钮是 Streamlit Cloud 的入口，本地演示时纯噪音 */
[data-testid="stAppDeployButton"], [data-testid="stToolbarActions"] { display: none !important; }
[data-testid="stDecoration"] { display: none; }
[data-testid="stMainBlockContainer"] {
  max-width: 1280px;
  padding: 2.4rem 2.6rem 4rem;
}
/* 注意：不要给 [data-testid="stSidebarNav"] 加 display:none ——
   Streamlit 1.39+ 的 st.navigation 页面链接就渲染在这个容器里，藏掉等于把导航删了。 */

/* ============ 侧边栏 ============ */
[data-testid="stSidebar"] {
  background: $sidebar_bg;
  border-right: 1px solid var(--border);
  backdrop-filter: blur(18px) saturate(140%);
}
[data-testid="stSidebar"] > div:first-child { padding-top: 1.1rem; }
[data-testid="stSidebar"] .block-container { padding-top: 0.6rem; }
/* 只设在容器上让子元素继承。绝不能写 [data-testid="stSidebar"] * ——
   那会把 Material 图标字体的 font-family 一起改掉，expander 的箭头、
   下拉框的三角都会退化成裸文字（"keyboard_arrow_down"）压在标题上。 */

/* ---- 折叠：原生按钮在这个版本里是 visibility:hidden，等于没给入口 ----
   Streamlit 1.67 会把侧栏折叠按钮渲染进 DOM，但挂 visibility:hidden（只在它认为
   合适的布局下才亮）。深色玻璃上一片空白的侧栏顶部，谁都看不出这儿能收。
   这里强制显形并给个看得见的外形：30×28 的玻璃药丸，悬停变紫。
   点下去是 Streamlit 自己的收起逻辑 —— 状态、横向宽度、localStorage 记忆都归它，
   我们只负责"让人看得见、点得着"，不自己造一套。 */
[data-testid="stSidebarCollapseButton"] {
  visibility: visible !important;
  display: inline-flex !important;
  align-items: center;
}
/* 注意这俩不是同一种结构：收起是「div 包 button」，展开的那个 testid 直接挂在
   button 上。写成后代选择器 `[stExpandSidebarButton] button` 是选不中的 —— 试过。 */
[data-testid="stSidebarCollapseButton"] button,
[data-testid="stExpandSidebarButton"] {
  width: 32px; height: 28px;
  display: grid; place-items: center;
  padding: 0;
  border: 1px solid var(--border);
  border-radius: 9px;
  background: var(--panel);
  color: var(--text-dim);
  cursor: pointer;
  transition: color .16s ease, border-color .16s ease, background .16s ease,
              box-shadow .16s ease;
}
[data-testid="stSidebarCollapseButton"] button:hover,
[data-testid="stExpandSidebarButton"]:hover {
  color: var(--text);
  border-color: var(--accent);
  background: var(--accent-bg);
  box-shadow: 0 0 0 3px rgba(139, 92, 246, 0.16);
}
/* 收起后主区左上角那个展开按钮：贴屏幕边太近，往外挪一点 */
[data-testid="stExpandSidebarButton"] { margin: 0 0 0 2px; }

/* 侧栏内容比屏幕高时要滚，一滚折叠按钮就跟着走了 —— 钉住表头，
   让人任何位置都能一键收回。底色用渐变淡出，免得硬切一条横边。 */
[data-testid="stSidebarHeader"] {
  position: sticky;
  top: 0;
  z-index: 6;
  padding-top: 6px;
  background: linear-gradient(180deg, $sidebar_bg 62%, transparent 100%);
}

.s2w-brand {
  display: flex; align-items: center; gap: 12px;
  padding: 4px 2px 16px;
}
.s2w-mark {
  width: 40px; height: 40px; border-radius: 13px;
  display: grid; place-items: center;
  background: linear-gradient(135deg, var(--accent) 0%, var(--accent2) 100%);
  box-shadow: 0 8px 22px rgba(124, 92, 255, 0.38);
  color: #fff; font-weight: 800; font-size: 17px; letter-spacing: -0.5px;
  flex: 0 0 auto;
}
.s2w-brand-name { font-size: 16px; font-weight: 700; color: var(--text); line-height: 1.2; }
/* 侧边栏状态卡 */
.s2w-side-card {
  border: 1px solid var(--border);
  border-radius: 14px;
  background: var(--panel);
  padding: 11px 13px;
  margin: 6px 0 14px;
  font-size: 12.5px;
  color: var(--text-dim);
  line-height: 1.85;
}
.s2w-side-card b { color: var(--text); font-weight: 600; }
/* 后台任务行（侧栏）：正在跑的执行 / 读图，切到任何页面都看得见 */
.s2w-side-job {
  display: flex; gap: 8px; align-items: flex-start;
  padding: 2px 0; line-height: 1.6;
}
.s2w-side-job + .s2w-side-job { margin-top: 8px; }
.s2w-side-job-mark { flex: 0 0 auto; font-size: 10px; line-height: 1.9; color: var(--text-dim); }
.s2w-side-job.live .s2w-side-job-mark { color: var(--accent); animation: s2w-pulse 1.7s ease-in-out infinite; }
.s2w-side-job.ok   .s2w-side-job-mark { color: var(--ok); }
.s2w-side-job.err  .s2w-side-job-mark { color: var(--err); }
.s2w-side-job-text { font-size: 12px; color: var(--text-dim); }
.s2w-side-job.live .s2w-side-job-text b { color: var(--accent); }
/* ============ 按钮 ============ */
.stButton > button, .stDownloadButton > button, .stFormSubmitButton > button {
  position: relative;
  border-radius: 11px;
  border: 1px solid var(--border-strong);
  background: var(--panel);
  color: var(--text);
  font-family: var(--font);
  font-weight: 560;
  padding: 0.42rem 1.05rem;
  transition: transform 0.14s ease, box-shadow 0.18s ease, border-color 0.18s ease;
  overflow: hidden;
}
.stButton > button:hover, .stDownloadButton > button:hover {
  transform: translateY(-1px);
  border-color: var(--accent);
  box-shadow: 0 8px 22px rgba(0, 0, 0, 0.22);
  color: var(--text);
}
.stButton > button:active, .stDownloadButton > button:active { transform: translateY(0); }

/* 主按钮：渐变底 + 一圈紫光。原先还有一道 3.6s 循环的白色扫光（shimmer），
   它让每个主按钮**一直**在动 —— 一页上有两个主按钮时，视线会跟着光来回跑。
   静态渐变已经能表达"这是主操作"，动效只留悬停时的一次轻微抬升。 */
.stButton > button[kind="primary"],
.stDownloadButton > button[kind="primary"],
.stFormSubmitButton > button[kind="primary"] {
  background: linear-gradient(120deg, var(--accent) 0%, var(--accent3) 55%, var(--accent2) 100%);
  border: 1px solid transparent;
  color: #fff;
  box-shadow: 0 10px 26px rgba(124, 92, 255, 0.34);
}

/* ============ 表单控件 ============ */
.stTextInput input, .stTextArea textarea, .stNumberInput input,
[data-baseweb="select"] > div, [data-baseweb="base-input"] {
  background: var(--input-bg) !important;
  color: var(--text) !important;
  border-color: var(--border) !important;
  border-radius: 10px !important;
  font-family: var(--font) !important;
}
.stTextInput input:focus, .stTextArea textarea:focus, .stNumberInput input:focus {
  border-color: var(--accent) !important;
  box-shadow: 0 0 0 3px var(--accent-bg) !important;
}
[data-testid="stWidgetLabel"] p, .stSelectbox label, .stSlider label {
  color: var(--text-dim) !important;
  font-size: 12.5px !important;
  font-weight: 500 !important;
}
[data-testid="stFileUploaderDropzone"] {
  background: var(--panel) !important;
  border: 1.5px dashed var(--border-strong) !important;
  border-radius: 14px !important;
}
[data-testid="stFileUploaderDropzone"]:hover { border-color: var(--accent) !important; }

/* 分段控件：原生的选中态是一块近白色的胶囊，放在深底上像贴了块膏药。
   这里统一成玻璃药丸，选中才用紫色。
   选择器按实测 DOM 写：容器是 ``stButtonGroup``，里面每个按钮带
   ``data-variant="segmented_control"``，选中项是 ``data-selected="true"``。
   （没有 ``stSegmentedControl`` 这个 testid —— 猜的写法一条都没命中。）

   当前界面**已经没有分段控件**了（上传页那个「流程图 / 工作流」随工作流画布
   上线撤掉，见已知边界 #43）。这段留着当备忘：删掉不省什么事，下次谁再引入
   ``st.segmented_control`` 又得重新量一遍 DOM；它不命中任何元素，没有运行开销。 */
[data-testid="stButtonGroup"] button[data-variant="segmented_control"] {
  font-family: var(--font) !important;
  font-size: 12.5px !important;
  font-weight: 560 !important;
  color: var(--text-dim) !important;
  background: var(--panel) !important;
  border: 1px solid var(--border) !important;
  border-radius: 9px !important;
}
[data-testid="stButtonGroup"] button[data-variant="segmented_control"] p {
  color: inherit !important;
}
[data-testid="stButtonGroup"] button[data-variant="segmented_control"]:hover {
  color: var(--text) !important;
  border-color: var(--accent) !important;
}
[data-testid="stButtonGroup"] button[data-variant="segmented_control"][data-selected="true"] {
  color: var(--text) !important;
  /* 用实色的低透明度紫，不直接用 --accent-bg（16% 叠在深底上偏灰，
     看起来像"被按下去了"而不是"选中了"）。描边给到实色，选中态才立得住。 */
  background: color-mix(in srgb, var(--accent) 26%, transparent) !important;
  border-color: var(--accent) !important;
}

/* ============ 标签页 ============ */
.stTabs [data-baseweb="tab-list"] {
  gap: 4px;
  border-bottom: 1px solid var(--border);
  padding-bottom: 2px;
}
.stTabs [data-baseweb="tab"] {
  height: 38px;
  border-radius: 10px 10px 0 0;
  color: var(--text-dim);
  font-family: var(--font);
  font-size: 13.5px;
  font-weight: 560;
  padding: 0 14px;
}
.stTabs [aria-selected="true"] {
  color: var(--text) !important;
  background: var(--accent-bg);
}
.stTabs [data-baseweb="tab-highlight"] { background: var(--accent) !important; }

/* ============ 数据表 / 编辑器 ============ */
[data-testid="stDataFrame"], [data-testid="stDataEditor"] {
  border: 1px solid var(--border);
  border-radius: 14px;
  overflow: hidden;
}
[data-testid="stDataFrame"] * { font-family: var(--font) !important; }

/* ============ 代码 / JSON ============ */
[data-testid="stCode"] pre, .stCode pre {
  background: var(--code-bg) !important;
  border: 1px solid var(--border);
  border-radius: 12px;
}
[data-testid="stCode"] code, .stCode code {
  font-family: var(--mono) !important;
  font-size: 12.5px !important;
}

/* ============ 折叠面板 / 提示条 ============ */
[data-testid="stExpander"] {
  border: 1px solid var(--border) !important;
  border-radius: 14px !important;
  background: var(--panel);
  overflow: hidden;
}
[data-testid="stExpander"] summary { font-weight: 560; color: var(--text); }
[data-testid="stAlert"] { border-radius: 12px; border: 1px solid var(--border); }

/* 带边框容器统一成玻璃卡 */
[data-testid="stVerticalBlockBorderWrapper"] {
  border-radius: var(--radius) !important;
  border-color: var(--border) !important;
  background: var(--panel);
  backdrop-filter: blur(12px);
}

/* ============ 自定义组件：hero ============ */
/* 一页一个标题、一句说明、一行元信息。装饰层（eyebrow 小标签、渐变词、
   徽章堆叠）已移除：四层信息压首屏，翻页时视线全被装饰吃掉。 */
.s2w-hero { padding: 0 0 14px; }
.s2w-h1 {
  font-size: 24px; font-weight: 620; letter-spacing: -0.2px;
  line-height: 1.32; margin: 0 0 6px; color: var(--text);
}
.s2w-sub { font-size: 13px; color: var(--text-dim); line-height: 1.65; max-width: 70ch; margin: 0; }
.s2w-meta {
  display: flex; flex-wrap: wrap; gap: 14px;
  margin-top: 8px; font-size: 11.5px; color: var(--text-faint);
}
.s2w-meta-item.ok   { color: var(--ok); }
.s2w-meta-item.warn { color: var(--warn); }
.s2w-meta-item.mute { color: var(--text-faint); }

/* ============ 自定义组件：卡片 ============ */
.s2w-card {
  position: relative;
  border-radius: 12px;
  padding: 14px 16px;
  background: var(--panel);
  border: 1px solid var(--border);
}
.s2w-card-title {
  font-size: 13px; font-weight: 620; color: var(--text);
  margin: 0 0 4px; display: flex; align-items: center; gap: 8px;
}
.s2w-card-body { font-size: 12.5px; color: var(--text-dim); line-height: 1.65; margin: 0; }

/* ============ 自定义组件：统计条 ============ */
/* 四个数字用一行文字表达：`6 节点 · 6 连线 · 0 错误`。以前是四张带渐变顶边的
   bento 卡，占 100px 高度却只装四个数；现在不占版面，也不抢图的位置。 */
.s2w-stats {
  display: flex; flex-wrap: wrap; align-items: baseline;
  gap: 18px; margin: 2px 0 16px;
  font-size: 12.5px; color: var(--text-faint);
}
.s2w-stat { display: inline-flex; align-items: baseline; gap: 5px; }
.s2w-stat b {
  font-size: 15px; font-weight: 600; color: var(--text);
  font-variant-numeric: tabular-nums;
}
.s2w-stat b.ok   { color: var(--ok); }
.s2w-stat b.warn { color: var(--warn); }
.s2w-stat b.err  { color: var(--err); }

/* ============ 自定义组件：徽章 / 药丸 ============ */
.s2w-badge {
  display: inline-flex; align-items: center; gap: 6px;
  border-radius: 999px; padding: 3px 10px;
  font-size: 11.5px; font-weight: 600; line-height: 1.6;
  border: 1px solid transparent; white-space: nowrap;
}
.s2w-badge.ok   { color: var(--ok);   background: var(--ok-bg);   border-color: color-mix(in srgb, var(--ok) 35%, transparent); }
.s2w-badge.warn { color: var(--warn); background: var(--warn-bg); border-color: color-mix(in srgb, var(--warn) 35%, transparent); }
.s2w-badge.err  { color: var(--err);  background: var(--err-bg);  border-color: color-mix(in srgb, var(--err) 35%, transparent); }
.s2w-badge.info { color: var(--accent); background: var(--accent-bg); border-color: color-mix(in srgb, var(--accent) 35%, transparent); }
.s2w-badge.mute { color: var(--text-dim); background: var(--scrim); border-color: var(--border); }
.s2w-dot { width: 6px; height: 6px; border-radius: 50%; background: currentColor; flex: 0 0 auto; }
.s2w-dot.live { animation: s2w-pulse 1.7s ease-in-out infinite; }
@keyframes s2w-pulse {
  0%, 100% { opacity: 1; box-shadow: 0 0 0 0 currentColor; }
  50%      { opacity: 0.55; box-shadow: 0 0 0 4px transparent; }
}

/* ============ 自定义组件：时间线（执行回放） ============ */
.s2w-timeline { position: relative; padding-left: 26px; }
.s2w-timeline::before {
  content: ""; position: absolute; left: 8px; top: 6px; bottom: 6px; width: 2px;
  background: linear-gradient(180deg, var(--accent), var(--accent2) 55%, transparent);
  opacity: 0.5; border-radius: 2px;
}
.s2w-ev {
  position: relative; margin-bottom: 9px; padding: 9px 12px;
  border-radius: 12px; border: 1px solid var(--border);
  background: var(--panel); font-size: 12.5px; color: var(--text-dim);
}
.s2w-ev::before {
  content: ""; position: absolute; left: -22px; top: 15px;
  width: 9px; height: 9px; border-radius: 50%;
  background: var(--text-faint); border: 2px solid var(--bg);
}
.s2w-ev.ok::before   { background: var(--ok); }
.s2w-ev.warn::before { background: var(--warn); }
.s2w-ev.err::before  { background: var(--err); }
.s2w-ev.active {
  border-color: color-mix(in srgb, var(--accent) 55%, transparent);
  background: var(--accent-bg);
  box-shadow: 0 0 0 1px var(--accent-bg), 0 8px 24px rgba(0, 0, 0, 0.18);
}
.s2w-ev.active::before {
  background: var(--accent);
  box-shadow: 0 0 0 4px var(--accent-bg);
  animation: s2w-pulse 1.6s ease-in-out infinite;
}
.s2w-ev-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 3px; }
.s2w-ev-step {
  font-family: var(--mono); font-size: 11px; font-weight: 700;
  color: var(--text-faint); letter-spacing: 0.04em;
}
.s2w-ev-node { font-weight: 640; color: var(--text); font-size: 12.5px; }
.s2w-ev-msg { color: var(--text-dim); font-size: 12px; line-height: 1.6; }
.s2w-var-chips { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 6px; }
.s2w-chip {
  font-family: var(--mono); font-size: 11px;
  padding: 2px 8px; border-radius: 7px;
  background: var(--scrim); border: 1px solid var(--border);
  color: var(--text-dim);
}
.s2w-chip b { color: var(--accent2); font-weight: 600; }

/* ============ 自定义组件：空状态 ============ */
.s2w-empty {
  border: 1.5px dashed var(--border-strong);
  border-radius: var(--radius);
  padding: 30px 24px; text-align: center;
  color: var(--text-faint); font-size: 13px; line-height: 1.8;
}
.s2w-empty-title {
  font-size: 15px; font-weight: 650; color: var(--text-dim); margin-bottom: 6px;
}

/* ============ 自定义组件：区块标题 ============ */
.s2w-section { display: flex; align-items: baseline; gap: 10px; margin: 22px 0 10px; }
.s2w-section-title {
  font-size: 15px; font-weight: 680; color: var(--text); letter-spacing: -0.2px;
}
.s2w-section-desc { font-size: 12px; color: var(--text-faint); }

/* ============ 图卡片 ============ */

/* 图卡片的画布本体由 interface/graph_edit.py 的组件自带样式（边框、滚动条、
   右下角缩放工具条都在组件内部隔离地写），这里只剩图例。以前那套
   `.s2w-canvas` / `.s2w-canvas-scroll`（静态缩小 + 横向滚动）已经没人用了。 */
.s2w-legend {
  display: flex; gap: 18px; flex-wrap: wrap; align-items: center;
  font-size: 12px; color: var(--text-faint); padding: 10px 8px 4px;
}
/* 每条图例自己是一行 inline-flex，i 当作固定宽的小线头。
   注意：虚线样式必须挂在 i 上，挂到 span 上会让整段文字顶边多出一条长虚线。 */
.s2w-legend span {
  display: inline-flex; align-items: center; gap: 7px; white-space: nowrap;
}
.s2w-legend i {
  display: inline-block; width: 22px; height: 0;
  border-top: 2px solid currentColor; flex: 0 0 22px;
}
.s2w-legend .solid { color: var(--text-dim); }
.s2w-legend .dashed { color: var(--warn); }
.s2w-legend .dashed i { border-top-style: dashed; }
/* 「图较宽、请左右拖动」：靠右放，别抢图例的主体位置 */
.s2w-legend .scroll-hint {
  margin-left: auto; color: var(--accent); font-variant-numeric: tabular-nums;
}

/* 进度条 */
[data-testid="stProgress"] > div > div > div {
  background: linear-gradient(90deg, var(--accent), var(--accent2));
  border-radius: 999px;
}

/* ============ 等待卡（识别 / 补全 / 执行时替代自带的细圈 spinner） ============ */
/* 为什么不用 st.spinner：在深底上只剩一根 12px 的灰线，字还挤成一行，
   看着像"页面死了"。这里给一张卡：标题 + 语气、耗时预期、会流动的进度条、
   以及"它在干什么"的阶段说明。阶段说明不是假进度——只是告诉用户
   这一步要经过哪些环节，让他知道值得等。 */
.s2w-work {
  border-radius: var(--radius);
  border: 1px solid var(--border);
  background:
    linear-gradient(180deg, rgba(255,255,255,0.035), transparent 65%),
    var(--panel);
  padding: 14px 16px 13px;
  box-shadow: var(--shadow);
  margin: 4px 0 10px;
}
.s2w-work-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.s2w-work-dots { display: inline-flex; gap: 4px; align-items: center; }
.s2w-work-dots i {
  width: 6px; height: 6px; border-radius: 50%;
  background: var(--accent); display: block; opacity: 0.35;
  animation: s2w-pulse 1.2s ease-in-out infinite;
}
.s2w-work-dots i:nth-child(2) { animation-delay: 0.16s; }
.s2w-work-dots i:nth-child(3) { animation-delay: 0.32s; }
.s2w-work-title { font-size: 13.5px; font-weight: 640; color: var(--text); letter-spacing: 0.2px; }
.s2w-work-hint { font-size: 12px; color: var(--text-dim); margin-left: auto; font-variant-numeric: tabular-nums; }
.s2w-work-bar {
  position: relative; height: 5px; border-radius: 999px; overflow: hidden;
  background: var(--border); margin: 12px 0 10px;
}
.s2w-work-bar span {
  position: absolute; top: 0; left: 0; height: 100%; width: 42%;
  border-radius: 999px;
  background: linear-gradient(90deg, transparent, var(--accent) 28%, var(--accent3) 66%, transparent);
  animation: s2w-sweep 1.5s ease-in-out infinite;
}
.s2w-work-steps {
  display: flex; align-items: center; gap: 6px; flex-wrap: wrap;
  font-size: 11.5px; color: var(--text-dim);
}
.s2w-work-steps b { font-weight: 600; color: var(--text-dim); }
.s2w-work-steps em { font-style: normal; color: var(--border-strong); }
@keyframes s2w-sweep {
  0%   { transform: translateX(-105%); }
  100% { transform: translateX(295%); }
}
@keyframes s2w-pulse {
  0%, 100% { opacity: 0.25; transform: translateY(0); }
  50%      { opacity: 1;    transform: translateY(-2px); }
}
@media (prefers-reduced-motion: reduce) {
  .s2w-work-bar span, .s2w-work-dots i { animation: none; }
  .s2w-work-bar span { width: 100%; opacity: 0.55; }
}

/* 图标字体兜底：任何通配规则都不许把它改掉，否则箭头会变成一行英文单词 */
[data-testid="stIconMaterial"],
span[data-testid="stIconMaterial"],
.material-symbols-rounded,
.material-icons {
  font-family: "Material Symbols Rounded", "Material Icons" !important;
  font-weight: normal !important;
  letter-spacing: normal !important;
  text-transform: none !important;
  line-height: 1 !important;
  font-feature-settings: "liga" !important;
}

/* 滚动条 */
::-webkit-scrollbar { width: 9px; height: 9px; }
::-webkit-scrollbar-track { background: transparent; }
::-webkit-scrollbar-thumb {
  background: var(--border-strong); border-radius: 999px;
}
::-webkit-scrollbar-thumb:hover { background: var(--accent); }

/* 截图友好：动效可关 */
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after {
    animation: none !important;
    transition: none !important;
  }
}
</style>
"""
)


def css(mode: str | None = None) -> str:
    """生成完整 ``<style>`` 文本。``safe_substitute`` 保证漏一个变量也不会炸。"""
    return _CSS.safe_substitute(palette(mode))


def inject(mode: str | None = None) -> None:
    """把主题样式注入当前页面（每次 rerun 都要调一次，Streamlit 不记住 DOM）。"""
    import streamlit as st

    st.markdown(css(mode), unsafe_allow_html=True)
