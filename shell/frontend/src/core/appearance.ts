// Shell 外观启动恢复：主题 + 自定义 CSS 变量 + 主题预设切换
//
// 持久化已经不在 localStorage，而在壳偏好（`shell-prefs.ts`，落盘于
// `<config_dir>/shell.json`）：本模块只负责"把偏好画到 html 上"与"校验外来写入"。
import {
  colorsJson, patchShellVars, setShellThemeWithVars, setShellVar, shellPrefs,
  type Theme,
} from './shell-prefs'
import {
  buildPresetVarsPatch, buildResetAppearancePatch, buildThemeSwitchCleanupPatch,
  type ThemePreset,
} from './theme-presets'
import { isStorableVarValue, isValidVarName, isValidVarValue } from './var-rules'

export type { Theme }
// 形状判据住在 var-rules.ts（偏好通路也要用同一份），这里转出去给既有调用方
export { isValidVarName, isValidVarValue }

/** 外观变量写入后广播的事件。
 *
 * 写入方有两处：设置页的样式面板，以及拖动分隔条（splitter）后的落盘。两边都写
 * 同一份偏好快照与同一个 html 内联，谁都不该拿自己那份过期快照整段覆盖对方 ——
 * 所以统一走 `setAppearanceVar()` / `setAppearanceVars()`，并靠这个事件把新值
 * 回灌给已挂载的界面（设置页是 v-show 常驻的，不重挂载）。
 */
export const APPEARANCE_CHANGED = 'cubby:appearance-changed'

/** 记录曾由外观模块写入 `html.style` 的变量名，便于删除或切主题时精确摘除内联覆盖。 */
const appliedVarKeys = new Set<string>()

function syncCustomColorsAttr(): void {
  document.documentElement.setAttribute('data-custom-colors', colorsJson())
}

/** 写入单个外观变量：改偏好 → 改 html 内联 → 广播。
 *
 * 两条写入路径（设置页面板、拖动分隔条）都经过这里，插件的 iframe 由
 * `data-custom-colors` 属性变化自动跟随，不需要为分隔条另开同步机制。
 */
export function setAppearanceVar(key: string, value: string): boolean {
  if (!isValidVarName(key) || !isStorableVarValue(value)) return false
  setShellVar(key, value)
  document.documentElement.style.setProperty(key, value)
  appliedVarKeys.add(key)
  syncCustomColorsAttr()
  window.dispatchEvent(new CustomEvent(APPEARANCE_CHANGED, { detail: { key, value } }))
  return true
}

/** 批量写入或清除外观变量（`null` 表示清除覆盖，让 `variables.css` 默认值生效）。 */
export function setAppearanceVars(vars: Record<string, string | null>): void {
  const sanitized: Record<string, string | null> = {}
  for (const [key, value] of Object.entries(vars)) {
    if (value === null) {
      sanitized[key] = null
      continue
    }
    if (!isValidVarName(key) || !isStorableVarValue(value)) continue
    sanitized[key] = value
  }
  if (!Object.keys(sanitized).length) return
  patchShellVars(sanitized)
  applyStoredAppearance()
  window.dispatchEvent(new CustomEvent(APPEARANCE_CHANGED, { detail: { batch: true } }))
}

export function getStoredTheme(): Theme {
  return shellPrefs().theme
}

/** 把偏好里的主题与自定义变量画到 html 上（首帧之前调用一次，之后由偏好变更驱动）。
 *
 * 相比旧版只增不删的做法，这里会摘除已从 `prefs.colors` 中删除的旧内联变量，
 * 避免“恢复默认”或切换主题后旧内联色永久压住 `[data-theme]` 规则。
 */
export function applyStoredAppearance(): void {
  const prefs = shellPrefs()
  const el = document.documentElement
  el.setAttribute('data-theme', prefs.theme)
  for (const key of [...appliedVarKeys]) {
    if (!(key in prefs.colors)) {
      el.style.removeProperty(key)
      appliedVarKeys.delete(key)
    }
  }
  Object.entries(prefs.colors).forEach(([key, value]) => {
    if (isValidVarName(key)) {
      el.style.setProperty(key, value)
      appliedVarKeys.add(key)
    }
  })
  // 写回 data-custom-colors：插件 iframe 的注入脚本靠 MutationObserver 同步它
  syncCustomColorsAttr()
}

/** 切换浅色/深色主题，并自动清除旧模式的表面配色覆盖（保留强调色、圆角、宽度与玻璃设置）。 */
export function setStoredTheme(theme: Theme): void {
  const cleanup = buildThemeSwitchCleanupPatch()
  setShellThemeWithVars(theme, cleanup)
  applyStoredAppearance()
  window.dispatchEvent(new CustomEvent(APPEARANCE_CHANGED, { detail: { batch: true } }))
}

/** 一键应用主题预设：原子切换 `light`/`dark`、清理旧覆盖并写入预设变量。 */
export function applyThemePreset(preset: ThemePreset): void {
  const patch = buildPresetVarsPatch(preset)
  setShellThemeWithVars(preset.theme, patch)
  applyStoredAppearance()
  window.dispatchEvent(new CustomEvent(APPEARANCE_CHANGED, { detail: { batch: true } }))
}

/** 恢复当前主题的默认外观：真正清除全部外观内联覆盖，而不是把当前色值重新写死。 */
export function resetStoredAppearance(): void {
  setAppearanceVars(buildResetAppearancePatch())
}
