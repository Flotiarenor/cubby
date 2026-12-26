// Android 原生壳与 Vue 壳之间的最小状态通道。
//
// Vue 仍是路由、插件状态和动作的唯一来源；Kotlin 只渲染一级导航、插件标题、
// 插件内导航和工具栏动作，并把用户意图发回这里。桌面浏览器不启用这条通道。

import type {
  PluginChromeActionVariant,
  PluginChromeNavItem,
  PluginChromeState,
  PluginManifest,
} from './plugin-loader'

export interface NativeShellPlugin {
  name: string
  label: string
  icon: string
  route: string
  active: boolean
}

export interface NativeShellAction {
  id: string
  label: string
  icon?: string
  variant?: PluginChromeActionVariant
  kind?: 'button' | 'text' | 'badge'
  disabled?: boolean
  active?: boolean
  placement?: 'leading' | 'trailing'
}

export interface NativeShellNavItem {
  id: string
  label: string
  icon?: string
  badge?: string
}

export interface NativeShellNavGroup {
  section?: string
  items: NativeShellNavItem[]
}

export interface NativeShellState {
  protocol: 1
  ready: boolean
  error: string
  screen: 'loading' | 'plugin' | 'settings' | 'status'
  route: string
  apps: NativeShellPlugin[]
  activePlugin: string | null
  title: string
  subtitle: string
  icon: string
  view: string
  nav: NativeShellNavGroup[]
  actions: NativeShellAction[]
  startup: { openDrawerOnLaunch: boolean }
}

export interface NativeShellIntent {
  type: 'intent'
  intent: 'selectRoute' | 'selectView' | 'runAction' | 'back'
  route?: string
  plugin?: string
  view?: string
  action?: string
  payload?: unknown
}

interface NativeHost {
  postMessage(message: string): void
  addEventListener(type: 'message', listener: (event: { data?: unknown }) => void): void
}

declare global {
  interface Window {
    __CUBBY_NATIVE_SHELL__?: boolean
    cubbyNative?: NativeHost
  }
}

export function isNativeShell(): boolean {
  return typeof window !== 'undefined' && window.__CUBBY_NATIVE_SHELL__ === true
}

export function postNativeShell(message: unknown): void {
  const host = window.cubbyNative
  if (!host) return
  try {
    host.postMessage(JSON.stringify(message))
  } catch (error) {
    console.warn('[NativeShell] 状态发送失败:', error)
  }
}

/**
 * 原生壳缩放作用于整个文档树时，iframe 里的 100vh 仍是缩放前的布局高度。
 * 按同一倒数补回 html/body/#app 的高度，让内容滚动区铺到原生底栏上沿。
 */
export function applyNativeContentZoom(frame: HTMLIFrameElement | null): void {
  if (!isNativeShell() || !frame) return
  const raw = getComputedStyle(document.documentElement)
    .getPropertyValue('--native-content-inverse').trim()
  const inverse = Number(raw)
  if (!Number.isFinite(inverse) || inverse <= 0) return
  try {
    const doc = frame.contentDocument
    if (!doc?.head) return
    let style = doc.getElementById('cubby-native-content-height') as HTMLStyleElement | null
    if (!style) {
      style = doc.createElement('style')
      style.id = 'cubby-native-content-height'
      doc.head.appendChild(style)
    }
    style.textContent = `html, body, #app { height: calc(100vh * ${inverse}) !important; }`
  } catch {
    // 内容文档不可访问时保持原有高度规则，不影响导航与返回。
  }
}

export function onNativeShellIntent(handler: (intent: NativeShellIntent) => void): () => void {
  const listener = (event: Event): void => {
    try {
      const detail = (event as CustomEvent<unknown>).detail
      const parsed = typeof detail === 'string' ? JSON.parse(detail) : detail
      if (!parsed || typeof parsed !== 'object' || parsed.type !== 'intent') return
      handler(parsed as NativeShellIntent)
    } catch (error) {
      console.warn('[NativeShell] 无法解析原生意图:', error)
    }
  }
  window.addEventListener('cubby:native-shell', listener)
  return () => window.removeEventListener('cubby:native-shell', listener)
}

function effectiveNav(chrome: PluginManifest['chrome'], state: PluginChromeState | undefined): NativeShellNavGroup[] {
  if (!chrome) return []
  const overrides = state?.nav || {}
  return (chrome.nav || []).map((group, index) => {
    const key = group.id || String(index)
    const groupPatch = overrides[key] || {}
    const items = (groupPatch.items || group.items || [])
      .map((item: PluginChromeNavItem) => {
        const patch = overrides[item.id] || {}
        const badge = patch.badge !== undefined
          ? patch.badge
          : (state?.badges?.[item.id] !== undefined ? state.badges[item.id] : item.badge)
        return {
          id: item.id,
          label: item.label,
          icon: item.icon,
          badge: badge || undefined,
          visible: patch.visible !== undefined ? patch.visible : item.visible,
        }
      })
      .filter(item => item.visible !== false)
      .map(({ visible: _visible, ...item }) => item)
    const visible = groupPatch.visible !== undefined ? groupPatch.visible : group.visible
    return { section: group.section, visible, items }
  }).filter(group => group.visible !== false && group.items.length > 0)
    .map(({ visible: _visible, ...group }) => group)
}

function effectiveActions(chrome: PluginManifest['chrome'], state: PluginChromeState | undefined): NativeShellAction[] {
  const overrides = state?.actions || {}
  return (chrome?.toolbar || [])
    .map(action => ({ ...action, ...(overrides[action.id] || {}) }))
    .filter(action => action.visible !== false)
    .map(action => ({
      id: action.id,
      label: action.label,
      icon: action.icon,
      variant: action.variant,
      kind: action.kind,
      disabled: action.disabled,
      active: action.active,
      placement: action.placement,
    }))
}

export function createNativeShellState(input: {
  ready: boolean
  error: string
  path: string
  plugins: PluginManifest[]
  activePlugin: string | null
  views: Record<string, string>
  states: Record<string, PluginChromeState>
  openDrawerOnLaunch: boolean
}): NativeShellState {
  const screen = input.path === '/settings'
    ? 'settings'
    : input.path === '/status'
      ? 'status'
      : input.activePlugin ? 'plugin' : 'loading'
  const apps = input.plugins.map(plugin => ({
    name: plugin.name,
    label: plugin.displayName,
    icon: plugin.icon,
    route: plugin.route,
    active: plugin.name === input.activePlugin,
  }))
  const active = input.plugins.find(plugin => plugin.name === input.activePlugin)
  if (!active) {
    return {
      protocol: 1,
      ready: input.ready,
      error: input.error,
      screen,
      route: input.path,
      apps,
      activePlugin: null,
      title: screen === 'settings' ? '设置' : '格子铺',
      subtitle: '',
      icon: screen === 'settings' ? 'icon:settings' : 'icon:package',
      view: '',
      nav: [],
      actions: [],
      startup: { openDrawerOnLaunch: input.openDrawerOnLaunch },
    }
  }
  const chrome = active.chrome
  const state = input.states[active.name]
  const brand = chrome?.brand || {}
  const view = state?.view !== undefined ? state.view : (input.views[active.name] || '')
  return {
    protocol: 1,
    ready: input.ready,
    error: input.error,
    screen,
    route: input.path,
    apps,
    activePlugin: active.name,
    title: brand.title || active.displayName,
    subtitle: brand.subtitle || '',
    icon: brand.icon || active.icon || 'icon:package',
    view,
    nav: effectiveNav(chrome, state),
    actions: effectiveActions(chrome, state),
    startup: { openDrawerOnLaunch: input.openDrawerOnLaunch },
  }
}
