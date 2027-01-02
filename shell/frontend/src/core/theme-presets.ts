// 现代主题预设、强调色板与外观变量分类（纯数据模块，无外部 import）。
//
// 与 `prefs-model.ts` 一样不依赖任何运行时模块，方便 Node 直接以
// `--experimental-strip-types` 加载并做契约与对比度回归校验。

export type ThemeMode = 'light' | 'dark'

export interface ThemePresetPreview {
  app: string
  surface: string
  sidebar: string
  accent: string
}

export interface ThemePreset {
  id: string
  name: string
  description: string
  theme: ThemeMode
  preview: ThemePresetPreview
  /** 覆盖在对应 `theme`（light / dark）基础变量之上的表面/文本/边框/强调色变量。
   *  默认浅色与默认深色的 `vars` 为空：直接回落到 `variables.css`，不在 html 上留多余内联覆盖。 */
  vars: Record<string, string>
}

export interface AccentPreset {
  id: string
  name: string
  accent: string
  hover: string
}

/** 属于“表面 / 文本 / 边框 / 侧栏”配色的变量集合。
 *
 *  切换浅色/深色模式或切换主题预设时，必须先清除这些键上的旧模式覆盖，否则上一种模式的
 *  内联 `style` 会以更高优先级压住 `[data-theme]`，导致切主题后仍停在旧底色或亮暗串色。
 *  非配色变量（圆角、导航宽、边栏宽、动效、玻璃参数、单插件透明度）不在此列，切主题时保留。 */
export const THEME_SURFACE_KEYS: readonly string[] = [
  '--bg-app',
  '--bg-surface',
  '--bg-elevated',
  '--bg-sidebar',
  '--bg-sub-sidebar',
  '--bg-hover',
  '--bg-active',
  '--text-primary',
  '--text-secondary',
  '--text-muted',
  '--text-sidebar',
  '--text-sidebar-active',
  '--border',
  '--border-dark',
  '--danger',
  '--danger-hover',
  '--danger-soft',
  '--success',
  '--warning',
]

/** 强调色键：由强调色板或预设写入；用户手动切换浅/深模式时保留，避免丢失已选强调色。 */
export const THEME_ACCENT_KEYS: readonly string[] = [
  '--accent',
  '--accent-hover',
]

/** 全部可由「外观」面板管理的变量（用于「恢复默认外观」彻底清除覆盖）。 */
export const ALL_APPEARANCE_RESET_KEYS: readonly string[] = [
  ...THEME_SURFACE_KEYS,
  ...THEME_ACCENT_KEYS,
  '--radius',
  '--radius-sm',
  '--radius-lg',
  '--nav-width',
  '--transition-fast',
  '--transition-normal',
]

/** 精选强调色板：一键切换强调色与悬停色，其余柔色由 CSS `color-mix` 自动派生。 */
export const ACCENT_PRESETS: readonly AccentPreset[] = [
  { id: 'blue', name: '晴空蓝', accent: '#2563eb', hover: '#1d4ed8' },
  { id: 'sky', name: '海盐蓝', accent: '#3b82f6', hover: '#60a5fa' },
  { id: 'indigo', name: '靛蓝紫', accent: '#6366f1', hover: '#4f46e5' },
  { id: 'violet', name: '暮光紫', accent: '#8b5cf6', hover: '#7c3aed' },
  { id: 'teal', name: '青碧', accent: '#0d9488', hover: '#0f766e' },
  { id: 'emerald', name: '森绿', accent: '#10b981', hover: '#059669' },
  { id: 'amber', name: '琥珀暖橙', accent: '#d97706', hover: '#b45309' },
  { id: 'rose', name: '绯红', accent: '#e11d48', hover: '#be123c' },
]

/** 现代主题预设：覆盖清亮、暖纸、炭黑、午夜蓝、幽林与纯黑六套完整配色。 */
export const THEME_PRESETS: readonly ThemePreset[] = [
  {
    id: 'default-light',
    name: '晴空浅灰',
    description: '清爽中性亮色，适合日间浏览',
    theme: 'light',
    preview: { app: '#f5f6f8', surface: '#ffffff', sidebar: '#eef1f6', accent: '#2563eb' },
    vars: {},
  },
  {
    id: 'warm-paper',
    name: '柔暖纸感',
    description: '低眩光暖米色调，适合阅读与漫画',
    theme: 'light',
    preview: { app: '#f4f0e8', surface: '#fcfaf5', sidebar: '#ebe5d9', accent: '#c26d1f' },
    vars: {
      '--bg-app': '#f4f0e8',
      '--bg-surface': '#fcfaf5',
      '--bg-elevated': '#ffffff',
      '--bg-sidebar': '#ebe5d9',
      '--bg-sub-sidebar': '#f7f3eb',
      '--bg-hover': '#e5dfd2',
      '--text-primary': '#26211c',
      '--text-secondary': '#63594e',
      '--text-muted': '#968b7e',
      '--text-sidebar': '#3b332b',
      '--text-sidebar-active': '#26211c',
      '--border': '#dfd7c8',
      '--border-dark': '#cfc5b3',
      '--accent': '#c26d1f',
      '--accent-hover': '#a45916',
    },
  },
  {
    id: 'default-dark',
    name: '深邃炭黑',
    description: '均衡冷灰暗色，默认主题',
    theme: 'dark',
    preview: { app: '#0f1217', surface: '#161b23', sidebar: '#12161e', accent: '#3b82f6' },
    vars: {},
  },
  {
    id: 'charcoal-dark',
    name: '夜幕炭灰',
    description: '中性炭黑阶梯与克制发丝线，柔和沉稳',
    theme: 'dark',
    preview: { app: '#222429', surface: '#282a30', sidebar: '#141518', accent: '#5865f2' },
    vars: {
      '--bg-app': '#222429',
      '--bg-surface': '#282a30',
      '--bg-elevated': '#2f3138',
      '--bg-sidebar': '#141518',
      '--bg-sub-sidebar': '#1b1c20',
      '--bg-hover': 'rgba(255, 255, 255, 0.07)',
      '--text-primary': '#eef0f4',
      '--text-secondary': '#a3a8b5',
      '--text-muted': '#727885',
      '--text-sidebar': '#c9cdd6',
      '--text-sidebar-active': '#ffffff',
      '--border': '#2e3038',
      '--border-dark': '#3a3d47',
      '--accent': '#5865f2',
      '--accent-hover': '#4752c4',
    },
  },
  {
    id: 'midnight-slate',
    name: '午夜蓝灰',
    description: '沉静深蓝石板层，柔和通透',
    theme: 'dark',
    preview: { app: '#0c1322', surface: '#131d31', sidebar: '#0f172a', accent: '#6366f1' },
    vars: {
      '--bg-app': '#0c1322',
      '--bg-surface': '#131d31',
      '--bg-elevated': '#1b2842',
      '--bg-sidebar': '#0f172a',
      '--bg-sub-sidebar': '#111a2e',
      '--bg-hover': 'rgba(148, 163, 184, 0.11)',
      '--text-primary': '#e2e8f0',
      '--text-secondary': '#94a3b8',
      '--text-muted': '#64748b',
      '--text-sidebar': '#cbd5e1',
      '--text-sidebar-active': '#ffffff',
      '--border': '#22304a',
      '--border-dark': '#1a253b',
      '--accent': '#6366f1',
      '--accent-hover': '#818cf8',
    },
  },
  {
    id: 'forest-night',
    name: '幽林暗绿',
    description: '低蓝光深苔绿，长时间使用更舒缓',
    theme: 'dark',
    preview: { app: '#0d1412', surface: '#141f1b', sidebar: '#101916', accent: '#10b981' },
    vars: {
      '--bg-app': '#0d1412',
      '--bg-surface': '#141f1b',
      '--bg-elevated': '#1b2a25',
      '--bg-sidebar': '#101916',
      '--bg-sub-sidebar': '#121c18',
      '--bg-hover': 'rgba(167, 243, 208, 0.08)',
      '--text-primary': '#e3ede8',
      '--text-secondary': '#8fa69b',
      '--text-muted': '#61786d',
      '--text-sidebar': '#c4d6cd',
      '--text-sidebar-active': '#ffffff',
      '--border': '#22332c',
      '--border-dark': '#1a2822',
      '--accent': '#10b981',
      '--accent-hover': '#34d399',
    },
  },
  {
    id: 'oled-black',
    name: '纯黑护眼',
    description: '极致高对比深黑底，适合暗光环境',
    theme: 'dark',
    preview: { app: '#050608', surface: '#101217', sidebar: '#090b0f', accent: '#3b82f6' },
    vars: {
      '--bg-app': '#050608',
      '--bg-surface': '#101217',
      '--bg-elevated': '#181c24',
      '--bg-sidebar': '#090b0f',
      '--bg-sub-sidebar': '#0c0e13',
      '--bg-hover': 'rgba(255, 255, 255, 0.08)',
      '--text-primary': '#eef2f6',
      '--text-secondary': '#949ca8',
      '--text-muted': '#666e7a',
      '--text-sidebar': '#cfd6e0',
      '--text-sidebar-active': '#ffffff',
      '--border': '#20242e',
      '--border-dark': '#161920',
    },
  },
]

export function findThemePreset(id: string): ThemePreset | undefined {
  return THEME_PRESETS.find(preset => preset.id === id)
}

/** 生成切换主题模式（light ↔ dark）时的变量清理补丁：清除旧模式的表面配色覆盖。 */
export function buildThemeSwitchCleanupPatch(): Record<string, null> {
  const patch: Record<string, null> = {}
  for (const key of THEME_SURFACE_KEYS) patch[key] = null
  return patch
}

/** 生成应用某个主题预设时的变量补丁：先清空旧表面覆盖，再写入预设自身变量。 */
export function buildPresetVarsPatch(preset: ThemePreset): Record<string, string | null> {
  const patch: Record<string, string | null> = {}
  for (const key of THEME_SURFACE_KEYS) patch[key] = null
  for (const key of THEME_ACCENT_KEYS) patch[key] = null
  for (const [key, value] of Object.entries(preset.vars)) {
    patch[key] = value
  }
  return patch
}

/** 生成「恢复默认外观」时的变量清理补丁：清空全部外观覆盖，让 `variables.css` 接管。 */
export function buildResetAppearancePatch(): Record<string, null> {
  const patch: Record<string, null> = {}
  for (const key of ALL_APPEARANCE_RESET_KEYS) patch[key] = null
  return patch
}

/** 判定当前 `(theme, colors)` 对应哪套预设（忽略用户单独换的强调色，使预设卡保持高亮）。 */
export function matchThemePresetId(theme: ThemeMode, colors: Record<string, string>): string | null {
  for (const preset of THEME_PRESETS) {
    if (preset.theme !== theme) continue
    let matched = true
    for (const key of THEME_SURFACE_KEYS) {
      const expected = preset.vars[key]
      const actual = colors[key]
      if (expected === undefined) {
        if (actual !== undefined) {
          matched = false
          break
        }
      } else if (actual !== expected) {
        matched = false
        break
      }
    }
    if (matched) return preset.id
  }
  return null
}
