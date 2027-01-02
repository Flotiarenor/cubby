<!--This product includes software developed by Flotiarenor. Copyright 2026 Flotiarenor-->
<script setup lang="ts">
/**
 * 壳渲染的插件页面骨架。
 *
 * 插件 iframe 只装内容；品牌块、左栏、导航、搜索、顶栏、状态栏与分隔条都在这里。
 * 插件通过消息上报标题/徽标/动作/导航/搜索/状态，壳只渲染声明与补丁，不解释业务。
 */
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import Icon from './Icon.vue'
import PluginExtensions from './PluginExtensions.vue'
import type { SchemaAction } from '../core/plugin-content'
import {
  freshnessEventScope,
  freshnessSyncTarget,
  normalizeNavHeaderAction,
} from '../core/plugin-chrome-protocol'
import type {
  PluginChromeNavHeaderAction,
  PluginChromeNavItem,
  PluginChromeRailItem,
  PluginChromeSpec,
  PluginChromeState,
  PluginChromeStatusAction,
  PluginChromeStatusItem,
  PluginChromeToolbarAction,
  PluginManifest,
} from '../core/plugin-loader'

const props = defineProps<{
  plugin: PluginManifest
  view?: string
  state?: PluginChromeState
  /** 页面背景不透明度（30–100）；缺省时退到壳的全局值。 */
  alpha?: number
  /** 本插件的 native 面板是否打开；关闭时清掉扩展入口的选中态。 */
  nativeOpen?: boolean
  /** native 面板的标题覆盖（显示在宿主顶栏，不再单独画 native 头部）。 */
  titleOverride?: string
  /** native 逻辑页上报的页面级动作，在宿主顶栏渲染。 */
  nativeActions?: SchemaAction[]
}>()

const emit = defineEmits<{
  (e: 'view', id: string): void
  (e: 'action', id: string, payload?: unknown): void
  (e: 'freshness', payload: { plugin: string; scope: string; report: unknown }): void
  (e: 'query', value: string): void
  (e: 'native', payload: { plugin: string; url: string; title: string }): void
  (e: 'native-action', action: { id: string; payload?: unknown }): void
}>()

interface ExtensionEntry {
  id?: string
  label?: string
  plugin?: string
  view?: string
  native?: { url?: string; title?: string } | null
}

const chrome = computed<PluginChromeSpec>(
  () => props.plugin.chrome || { brand: {}, nav: [] },
)
const brand = computed(() => chrome.value.brand || {})
const sidebarBrandTitle = computed(() => (
  ui.value.brand?.title !== undefined
    ? ui.value.brand.title
    : (brand.value.title || props.plugin.displayName)
))
const sidebarBrandSubtitle = computed(() => (
  ui.value.brand?.subtitle !== undefined
    ? ui.value.brand.subtitle
    : (brand.value.subtitle || '')
))
const showRail = computed(() => chrome.value.rail === true)
const railItems = computed<PluginChromeRailItem[]>(() => ui.value.rail?.items || [])
const railActiveId = computed(() => ui.value.rail?.activeId || '')
const railFooter = computed(() => ui.value.rail?.footerAction || null)

function railShortText(item: PluginChromeRailItem): string {
  const raw = (item.short || item.label || '').trim()
  if (!raw) return '·'
  return Array.from(raw).slice(0, 2).join('')
}

function onRailSelect(id: string): void {
  if (!id) return
  emit('action', 'chrome:rail-select', { id })
}

function onRailFooter(): void {
  const footer = railFooter.value
  emit('action', 'chrome:rail-footer', { id: footer?.id || 'add' })
}

function onModalDimClick(): void {
  emit('action', 'chrome:modal-close')
}
const ui = computed<PluginChromeState>(() => props.state || {
  title: brand.value.title || props.plugin.displayName,
  subtitle: brand.value.subtitle || '',
  badges: {},
  status: { text: '正在读取…', state: 'idle' },
})
const pageStyle = computed<Record<string, string>>(() => ({
  '--plugin-brand-2': brand.value.accent || 'var(--accent)',
  '--plugin-glass-alpha': `${props.alpha ?? 84}%`,
}))

/** 运行期动作补丁：按 id 合并到声明上，再过滤掉 visible=false。 */
const actions = computed<PluginChromeToolbarAction[]>(() => {
  const overrides = ui.value.actions || {}
  return (chrome.value.toolbar || [])
    .map(action => ({ ...action, ...(overrides[action.id] || {}) }))
    .filter(action => action.visible !== false)
})

/** leading 固定渲染在标题左侧，不参与右侧溢出测量与 More 菜单。 */
const leadingActions = computed(() => actions.value.filter(action => action.placement === 'leading'))
const trailingActions = computed(() => actions.value.filter(action => action.placement !== 'leading'))

const collapsedOverrides = ref<Record<string, boolean>>({})

/** 运行期导航补丁：组可按 group id / 序号替换 items 或整体显隐；项按 item id 显隐/改徽标。 */
const navGroups = computed(() => (chrome.value.nav || []).map((group, index) => {
  const key = group.id || String(index)
  const navOverrides = ui.value.nav || {}
  const hasGroupPatch = Object.prototype.hasOwnProperty.call(navOverrides, key)
  const groupPatch = navOverrides[key] || {}
  const items = (groupPatch.items || group.items || [])
    .map((item: PluginChromeNavItem) => {
      const patch = (ui.value.nav || {})[item.id] || {}
      return {
        ...item,
        badge: patch.badge !== undefined
          ? patch.badge
          : (ui.value.badges?.[item.id] !== undefined ? ui.value.badges[item.id] : item.badge),
        badgeVariant: patch.badgeVariant !== undefined ? patch.badgeVariant : item.badgeVariant,
        meta: patch.meta !== undefined ? patch.meta : item.meta,
        visible: patch.visible !== undefined ? patch.visible : item.visible,
      }
    })
    .filter(item => item.visible !== false)
  const collapsible = groupPatch.collapsible !== undefined ? !!groupPatch.collapsible : !!group.collapsible
  const defaultCollapsed = groupPatch.collapsed !== undefined ? !!groupPatch.collapsed : !!group.collapsed
  // 组 patch 整组替换：有运行期 patch 时，headerAction 未随组 patch 一起来即清除；
  // 还没有运行期 patch（首帧）才回退到 manifest 的静态声明。
  const headerAction = hasGroupPatch
    ? (Object.prototype.hasOwnProperty.call(groupPatch, 'headerAction')
      ? normalizeNavHeaderAction(groupPatch.headerAction)
      : null)
    : normalizeNavHeaderAction(group.headerAction)
  return {
    key,
    sectionKey: 'nav:' + key,
    section: group.section,
    visible: groupPatch.visible !== undefined ? groupPatch.visible : group.visible,
    collapsible,
    defaultCollapsed,
    dynamic: !!group.dynamic,
    headerAction,
    items,
  }
}).filter(group => (
  group.visible !== false
  && (group.items.length > 0 || !!group.headerAction || group.dynamic)
)))

function isGroupCollapsed(group: { key: string; collapsible: boolean; defaultCollapsed: boolean }): boolean {
  if (!group.collapsible) return false
  if (Object.prototype.hasOwnProperty.call(collapsedOverrides.value, group.key)) {
    return collapsedOverrides.value[group.key]
  }
  return group.defaultCollapsed
}

function toggleNavGroup(group: { key: string; collapsible: boolean; defaultCollapsed: boolean }): void {
  if (!group.collapsible) return
  collapsedOverrides.value = {
    ...collapsedOverrides.value,
    [group.key]: !isGroupCollapsed(group),
  }
}

function onNavAction(sectionId: string, action: PluginChromeNavHeaderAction | null): void {
  if (!action || !action.id) return
  emit('action', 'chrome:nav-action', { sectionId, actionId: action.id })
}

function navActionTitle(action: PluginChromeNavHeaderAction | null): string {
  return action?.title || ''
}

function navActionId(action: PluginChromeNavHeaderAction | null): string {
  return action?.id || ''
}

function navActionIcon(action: PluginChromeNavHeaderAction | null): string {
  return action?.icon || ''
}

/** 侧栏 section：导航组 + 扩展区，按 manifest 的 sidebarOrder 排序。 */
const sidebarSections = computed(() => {
  type SidebarSection =
    | { kind: 'nav'; key: string; group: (typeof navGroups.value)[number] }
    | { kind: 'extensions'; key: string; title?: string }
  const navs: SidebarSection[] = navGroups.value.map(group => ({ kind: 'nav', key: group.sectionKey, group }))
  const sections: SidebarSection[] = [...navs]
  if (chrome.value.extensions) {
    sections.push({
      kind: 'extensions',
      key: 'extensions',
      title: chrome.value.extensions.title,
    })
  }
  const byKey = new Map(sections.map(section => [section.key, section]))
  const defaults = (chrome.value.sidebarOrder || [])
    .filter(key => byKey.has(key))
  for (const section of sections) {
    if (!defaults.includes(section.key)) defaults.push(section.key)
  }
  return defaults.map(key => byKey.get(key)!)
})

const search = computed(() => ({
  placeholder: '搜索…',
  ...(chrome.value.search || {}),
  ...(ui.value.search || {}),
}))
const showSearch = computed(() => !!chrome.value.search && search.value.enabled !== false)
const query = ref('')
const searchExpanded = ref(false)
let queryTimer = 0
async function toggleSearch(): Promise<void> {
  searchExpanded.value = !searchExpanded.value
  if (!searchExpanded.value) return
  await nextTick()
  searchRef.value?.querySelector('input')?.focus()
}
function stopQueryTimer(): void {
  if (queryTimer) window.clearTimeout(queryTimer)
  queryTimer = 0
}
function onQueryInput(): void {
  stopQueryTimer()
  queryTimer = window.setTimeout(() => emit('query', query.value.trim()), 250)
}

// 内容页要求清空输入框：`clear` 是递增序号，壳只在序号变化时执行一次。
// 用序号而不是布尔，是因为内容页可能在两次清空之间没有新的 chrome 上报。
let lastSearchClear = 0
watch(() => search.value.clear, (clear) => {
  if (clear === undefined || clear === null || clear === false) return
  const seq = typeof clear === 'number' ? clear : 1
  if (seq <= lastSearchClear) return
  lastSearchClear = seq
  stopQueryTimer()
  query.value = ''
})

// 内容页显式给出的输入值：只在内容页主动回填时上报（入口重置/切视图），
// 壳自己的输入不回声，因此这里可以无条件对齐。
watch(() => search.value.value, (value) => {
  if (typeof value !== 'string' || value === query.value) return
  stopQueryTimer()
  query.value = value
})

const statusSpec = computed(() => (
  typeof chrome.value.status === 'object' && chrome.value.status ? chrome.value.status : {}
))
const showStatus = computed(() => chrome.value.status !== undefined && chrome.value.status !== false)
// 迷你 EQ：状态声明为 eq-text 且内容页上报播放中（state=ok）时，用四柱动画代替状态点。
// data-status-kind 把声明值也写进 DOM，便于审计工具区分"声明是 dot-text"与"声明没生效"。
const statusKind = computed(() => statusSpec.value.kind || 'dot-text')
const statusEq = computed(() => (
  statusKind.value === 'eq-text' && ui.value.status.state === 'ok'
))
const statusItems = computed<PluginChromeStatusItem[]>(() => (
  ui.value.statusItems?.length ? ui.value.statusItems : (statusSpec.value.items || [])
))
const statusRich = computed(() => (
  statusItems.value.some(item => (item.actions && item.actions.length > 0) || !!item.subtext)
))

function onStatusAction(itemId: string, action: PluginChromeStatusAction): void {
  if (!itemId || !action?.id) return
  emit('action', 'chrome:status-action', { itemId, actionId: action.id })
}
const activeExtensionId = ref('')
const activeView = computed(() => (
  activeExtensionId.value
    ? ''
    : (ui.value.view !== undefined ? ui.value.view : (props.view || ''))
))

function extensionKey(entry: ExtensionEntry): string {
  return entry.id || entry.view || entry.plugin || ''
}

function badgeFor(item: PluginChromeNavItem): string {
  return item.badge || ''
}

function actionClass(action: PluginChromeToolbarAction): Record<string, boolean> {
  return {
    'btn-primary': action.variant === 'primary',
    'btn-danger': action.variant === 'danger',
    active: !!action.active,
    'plugin-action-disabled': !!action.disabled,
    'plugin-action-icon': !!(action.iconOnly && action.icon),
  }
}

function runAction(action: PluginChromeToolbarAction): void {
  if (action.disabled) return
  emit('action', action.id)
}

// ---- 顶栏动作溢出 ----
// 标题至少保留 160px；搜索/freshness/文本徽标是固定项；按钮按优先级塞进剩余宽度，
// 放不下的进「更多」菜单。菜单是页面内 DOM，不改插件 action id/visible/disabled/active。
const toolbarRef = ref<HTMLElement | null>(null)
const leadingRef = ref<HTMLElement | null>(null)
const actionsRef = ref<HTMLElement | null>(null)
const measureRef = ref<HTMLElement | null>(null)
const moreMeasureRef = ref<HTMLElement | null>(null)
const searchRef = ref<HTMLElement | null>(null)
const freshnessRef = ref<HTMLElement | null>(null)
const moreRef = ref<HTMLElement | null>(null)
const moreButtonRef = ref<HTMLButtonElement | null>(null)
const menuRef = ref<HTMLElement | null>(null)
const visibleActionIndexes = ref<number[]>([])
const overflowActionIndexes = ref<number[]>([])
const menuOpen = ref(false)
const toolbarCompact = ref(false)
const toolbarTight = ref(false)
const toolbarUltra = ref(false)
let measureTimer = 0
let toolbarObserver: ResizeObserver | null = null

const measureCandidates = computed(() => trailingActions.value
  .map((action, index) => ({ action, index }))
  .filter(({ action }) => action.kind !== 'text' && action.kind !== 'badge'))

function isFixedAction(action: PluginChromeToolbarAction): boolean {
  return action.kind === 'text' || action.kind === 'badge'
}

function actionPriority(index: number): number {
  const action = trailingActions.value[index]
  if (!action) return 0
  if (action.id === 'back') return 110
  if (action.active || action.variant === 'primary') return 100
  if (action.id === 'multi-select') return 90
  if (action.id === 'settings') return 70
  if (action.variant === 'danger') return 60
  if (action.id === 'refresh') return 40
  return 10
}

function scheduleMeasure(): void {
  if (measureTimer) return
  measureTimer = window.setTimeout(() => {
    measureTimer = 0
    void measureActions()
  }, 0)
}

async function measureActions(): Promise<void> {
  await nextTick()
  const toolbar = toolbarRef.value
  const actionsBox = actionsRef.value
  const measureBox = measureRef.value
  if (!toolbar || !actionsBox || !measureBox) return

  // 先按真实 toolbar 宽度切紧凑档位；档位会改变搜索/freshness/标签宽度，
  // 因此切换后必须再渲染一帧，随后才读宽度。
  const nextCompact = toolbar.clientWidth < 900
  const nextTight = toolbar.clientWidth < 600
  const nextUltra = toolbar.clientWidth < 300
  if (nextCompact !== toolbarCompact.value
      || nextTight !== toolbarTight.value
      || nextUltra !== toolbarUltra.value) {
    toolbarCompact.value = nextCompact
    toolbarTight.value = nextTight
    toolbarUltra.value = nextUltra
    await nextTick()
    if (!toolbar.isConnected) return
  }

  const widths = new Map<number, number>()
  measureBox.querySelectorAll<HTMLElement>('[data-measure-action]').forEach(node => {
    const index = Number(node.dataset.measureAction)
    if (Number.isFinite(index)) widths.set(index, node.getBoundingClientRect().width)
  })

  const fixedIndexes = trailingActions.value
    .map((action, index) => ({ action, index }))
    .filter(({ action }) => isFixedAction(action))
    .map(({ index }) => index)
  const fixedWidth = fixedIndexes.reduce((sum, index) => {
    const node = actionsBox.querySelector<HTMLElement>(`[data-action-index="${index}"]`)
    return sum + (node ? node.getBoundingClientRect().width : 0)
  }, 0)
  const searchWidth = searchRef.value ? searchRef.value.getBoundingClientRect().width : 0
  const freshnessWidth = freshnessRef.value ? freshnessRef.value.getBoundingClientRect().width : 0
  const moreWidth = moreMeasureRef.value
    ? moreMeasureRef.value.getBoundingClientRect().width
    : 76
  // 折叠/隐藏后的零宽元素不再占 flex gap，固定项计数必须按真实宽度算。
  const fixedCount = fixedIndexes.length
    + (searchWidth > 0 ? 1 : 0)
    + (freshnessWidth > 0 ? 1 : 0)
  const baseWidth = fixedWidth + searchWidth + freshnessWidth
  const candidates = measureCandidates.value.map(item => item.index)
  if (!candidates.length) {
    visibleActionIndexes.value = fixedIndexes
    overflowActionIndexes.value = []
    menuOpen.value = false
    return
  }

  const compact = toolbar.clientWidth < 800
  const leadingWidth = leadingRef.value ? leadingRef.value.getBoundingClientRect().width : 0
  const heading = toolbar.querySelector<HTMLElement>('.plugin-heading')
  const headingMin = heading
    ? Number.parseFloat(getComputedStyle(heading).minWidth) || 64
    : 64
  // 按 toolbar 的真实宽度测量，而不是 viewport：侧栏/分栏改变时剩余宽度也会变。
  const toolbarStyle = getComputedStyle(toolbar)
  const paddingX = (Number.parseFloat(toolbarStyle.paddingLeft) || 0)
    + (Number.parseFloat(toolbarStyle.paddingRight) || 0)
  const toolbarGap = Number.parseFloat(toolbarStyle.columnGap) || 12
  const available = Math.max(
    0,
    toolbar.clientWidth - paddingX - leadingWidth - headingMin
      - toolbarGap * (leadingWidth ? 2 : 1),
  )
  if (!available) {
    visibleActionIndexes.value = [
      ...fixedIndexes,
      ...(compact && candidates.length
        ? [[...candidates].sort((a, b) => (
          actionPriority(b) - actionPriority(a) || a - b
        ))[0]]
        : candidates),
    ].sort((a, b) => a - b)
    overflowActionIndexes.value = candidates.filter(index => !visibleActionIndexes.value.includes(index))
    return
  }

  const totalFor = (visible: Set<number>): number => {
    const overflow = visible.size < candidates.length
    const count = fixedCount + visible.size + (overflow ? 1 : 0)
    if (!count) return 0
    const actionGap = Number.parseFloat(getComputedStyle(actionsBox).columnGap) || 8
    let width = baseWidth + (overflow ? moreWidth : 0)
    visible.forEach(index => { width += widths.get(index) || 0 })
    return width + actionGap * (count - 1)
  }

  let visible = new Set<number>(candidates)
  if (compact) {
    const kept = [...candidates].sort((a, b) => (
      actionPriority(b) - actionPriority(a) || a - b
    ))[0]
    visible = new Set(kept === undefined ? [] : [kept])
  }
  while (visible.size && totalFor(visible) > available) {
    const drop = [...visible].sort((a, b) => (
      actionPriority(a) - actionPriority(b) || b - a
    ))[0]
    visible.delete(drop)
  }

  const nextVisible = [...fixedIndexes, ...visible].sort((a, b) => a - b)
  const nextOverflow = candidates.filter(index => !visible.has(index))
  visibleActionIndexes.value = nextVisible
  overflowActionIndexes.value = nextOverflow
  if (!nextOverflow.length) menuOpen.value = false
}

function moreMenuItems(): HTMLButtonElement[] {
  if (!menuRef.value) return []
  return Array.from(menuRef.value.querySelectorAll<HTMLButtonElement>('.plugin-more-item:not([disabled])'))
}

async function openMore(): Promise<void> {
  if (menuOpen.value || !overflowActionIndexes.value.length) return
  menuOpen.value = true
  await nextTick()
  const items = moreMenuItems()
  if (items.length) items[0].focus()
  else menuRef.value?.focus()
}

function closeMore(returnFocus = true): void {
  if (!menuOpen.value) return
  menuOpen.value = false
  if (returnFocus) {
    void nextTick(() => {
      if (moreButtonRef.value?.isConnected) moreButtonRef.value.focus()
    })
  }
}

function toggleMore(): void {
  if (menuOpen.value) closeMore()
  else void openMore()
}

function onMoreKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') {
    event.preventDefault()
    closeMore()
    return
  }
  if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp'
      && event.key !== 'Home' && event.key !== 'End') return
  const items = moreMenuItems()
  if (!items.length) return
  event.preventDefault()
  const current = items.indexOf(document.activeElement as HTMLButtonElement)
  let next = 0
  if (event.key === 'ArrowDown') next = current < 0 ? 0 : (current + 1) % items.length
  else if (event.key === 'ArrowUp') next = current <= 0 ? items.length - 1 : current - 1
  else if (event.key === 'End') next = items.length - 1
  items[next].focus()
}

function onMoreFocusOut(event: FocusEvent): void {
  const next = event.relatedTarget as Node | null
  if (!next) return
  if (moreRef.value?.contains(next)) return
  closeMore(false)
}

function onDocumentPointerDown(event: PointerEvent): void {
  const target = event.target as Node | null
  if (!target) return
  if (searchExpanded.value && !searchRef.value?.contains(target)) {
    searchExpanded.value = false
  }
  if (!menuOpen.value) return
  if (moreRef.value?.contains(target) || menuRef.value?.contains(target)) return
  closeMore(false)
}

function runOverflowAction(index: number): void {
  const action = trailingActions.value[index]
  if (!action || action.disabled) return
  closeMore()
  runAction(action)
}

watch(actions, () => {
  menuOpen.value = false
  scheduleMeasure()
}, { deep: true })

watch(overflowActionIndexes, (indexes) => {
  if (!indexes.length) menuOpen.value = false
})

watch([showSearch, () => props.nativeOpen, () => !!chrome.value.freshness], scheduleMeasure)

/** 扩展入口：native 交给壳的 NativePanel；view 型交给内容页（如网易云原生视图）。 */
function onOpenExtension(entry: ExtensionEntry): void {
  activeExtensionId.value = extensionKey(entry)
  if (entry.native && entry.native.url && entry.plugin) {
    emit('native', {
      plugin: entry.plugin,
      url: entry.native.url,
      title: String(entry.native.title || entry.label || entry.plugin),
    })
    return
  }
  if (entry.view) emit('view', entry.view)
}

function selectNav(id: string): void {
  activeExtensionId.value = ''
  emit('view', id)
}

watch(() => props.nativeOpen, (open) => {
  if (!open && activeExtensionId.value) activeExtensionId.value = ''
})
/**
 * 内容页上报的同步作用域（`cubby:chrome` 的 `freshness_scope`）。
 *
 * 它随运行期状态到达（`props.state`，由 `mergeChromeState` 归一化），不是 manifest 的
 * `chrome` 声明：清单声明描述"页面长什么样"，作用域描述"内容页当前在哪一层"。
 */
const freshnessScope = computed(() => {
  const raw = ui.value.freshness_scope
  return typeof raw === 'string' ? raw : ''
})

type FreshnessController = { destroy?: () => void; autoSync?: (scope?: string) => void }
const freshness = ref<FreshnessController | null>(null)
type FreshnessComponent = {
  mount?: (opts: Record<string, unknown>) => FreshnessController | null | undefined
}

/**
 * 被动同步当前作用域：挂载后与视图 / 作用域变化时各触发一次，不做轮询。
 *
 * 这一步是「外部新增的文件能被看到」的唯一自动入口 —— `Freshness.mount` 只渲染控件
 * 并读一次状态，它自己不扫盘。`autoSync` 内部有去抖，壳侧引擎还有最小间隔。
 * 决策（控件在不在、要不要跳过）在 `freshnessSyncTarget`，Node 用例直接驱动它。
 */
function syncFreshness(): void {
  const target = freshnessSyncTarget(freshness.value, freshnessScope.value, {
    // native 面板打开时内容 iframe 被 v-show 隐藏：这期间不扫盘，关闭面板会重新挂载并再同步。
    blocked: !!props.nativeOpen,
  })
  if (!target) return
  target.controller.autoSync(target.scope)
}

/**
 * 统一刷新有了结论：把报告交给内容页。
 *
 * 两条都发：`freshness` 带 `scope` 与后端报告，内容页据此决定重载哪一层；
 * `action: refresh` 是旧协议，只认它的内容页仍然要能重载。同源消息按发送顺序投递，
 * 富事件先到、旧 action 随后。两条都处理的内容页按到达顺序去重：`refresh` 带着
 * payload 到达时说明它属于刚刚那条富事件（回声），只重载一次。
 */
function onFreshnessChange(report: unknown): void {
  const payload = {
    plugin: props.plugin.name,
    // 报告自己的 `scope` 是这次同步实际用的作用域；用交付时的当前值会在换目录后错层重载。
    scope: freshnessEventScope(report, freshnessScope.value),
    report,
  }
  emit('freshness', payload)
  emit('action', 'refresh', payload)
}

/** 挂载统一「同步 / 校验」控件；挂载点会在 native 面板开/关时被重建。 */
function mountFreshness(): void {
  const spec = chrome.value.freshness
  const container = freshnessRef.value
  if (!spec || !container) return
  const Freshness = (window as unknown as { Freshness?: FreshnessComponent }).Freshness
  if (!Freshness || typeof Freshness.mount !== 'function') return
  const unit = typeof spec === 'object' && spec.unit ? spec.unit : '项'
  freshness.value = Freshness.mount({
    plugin: props.plugin.name,
    container,
    unit,
    scope: freshnessScope.value,
    onChange: onFreshnessChange,
  }) || null
  // 挂载即同步一次：首帧内容页通常还没上报 `freshness_scope`，作用域到达时下面的
  // watch 会再触发一次；两次之间的重复请求由壳侧引擎的去抖挡掉。
  syncFreshness()
  // Freshness 挂载后才有关闭/校验按钮的真实宽度；首轮测量不能把它当成 0。
  scheduleMeasure()
}

function dropFreshness(): void {
  if (freshness.value && typeof freshness.value.destroy === 'function') freshness.value.destroy()
  freshness.value = null
}

// native 面板打开时顶栏整块换成面板动作（v-if / v-else），freshness 的挂载点随之
// 被删除；关闭面板后 Vue 只会建一个新的空 div。若只在 onMounted 挂一次，控件从此
// 消失（旧实例还挂在已移除的节点上继续轮询）。以 ref 变化为准重新挂载。
watch(freshnessRef, () => {
  dropFreshness()
  mountFreshness()
}, { flush: 'post' })

// 视图或作用域变化 = 用户换了一层目录、或从别的插件切回来：再被动同步一次。
// 首次同步由 mountFreshness 负责，所以这里不 immediate；不做轮询。
watch([activeView, freshnessScope], () => {
  syncFreshness()
})

onMounted(() => {
  window.addEventListener('resize', scheduleMeasure)
  window.addEventListener('pointerdown', onDocumentPointerDown)
  if (toolbarRef.value && typeof ResizeObserver !== 'undefined') {
    toolbarObserver = new ResizeObserver(() => scheduleMeasure())
    toolbarObserver.observe(toolbarRef.value)
  }
  scheduleMeasure()
})

onBeforeUnmount(() => {
  stopQueryTimer()
  window.removeEventListener('resize', scheduleMeasure)
  window.removeEventListener('pointerdown', onDocumentPointerDown)
  if (toolbarObserver) {
    toolbarObserver.disconnect()
    toolbarObserver = null
  }
  if (measureTimer) window.clearTimeout(measureTimer)
  measureTimer = 0
  closeMore(false)
  dropFreshness()
})
</script>

<template>
  <div
    class="plugin-page"
    :class="{ 'plugin-page--has-rail': showRail }"
    :style="pageStyle"
    :data-active-view="activeView"
  >
    <aside v-if="showRail" class="plugin-rail" aria-label="空间列表">
      <div class="plugin-rail-list obx-scroll">
        <button
          v-for="item in railItems"
          :key="item.id"
          type="button"
          class="plugin-rail-item"
          :class="{ active: railActiveId === item.id }"
          :data-rail-id="item.id"
          :title="item.label"
          :aria-label="item.label"
          :aria-current="railActiveId === item.id ? 'true' : undefined"
          @click="onRailSelect(item.id)"
        >
          <span class="plugin-rail-pill" aria-hidden="true"></span>
          <span class="plugin-rail-avatar">
            <Icon v-if="item.icon && item.icon.startsWith('icon:')" :name="item.icon" />
            <span v-else class="plugin-rail-short">{{ railShortText(item) }}</span>
          </span>
          <span
            v-if="item.statusDot && item.statusDot !== 'idle'"
            class="plugin-rail-dot"
            :data-state="item.statusDot"
            aria-hidden="true"
          ></span>
          <span
            v-if="item.badge"
            class="plugin-rail-badge"
            :data-variant="item.badgeVariant || 'danger'"
          >{{ item.badge }}</span>
        </button>
      </div>
      <template v-if="railFooter">
        <div v-if="railItems.length" class="plugin-rail-divider" aria-hidden="true"></div>
        <button
          type="button"
          class="plugin-rail-add"
          :title="railFooter.label"
          :aria-label="railFooter.label"
          @click="onRailFooter"
        >
          <Icon v-if="railFooter.icon && railFooter.icon.startsWith('icon:')" :name="railFooter.icon" />
          <span v-else aria-hidden="true">+</span>
        </button>
      </template>
      <div v-if="ui.modalOpen" class="plugin-chrome-dim" aria-hidden="true" @click="onModalDimClick"></div>
    </aside>

    <aside
      class="plugin-chrome-sidebar"
      data-obx-splitter="--sub-sidebar-width"
      data-obx-splitter-min="180"
      data-obx-splitter-reserve="320"
      data-obx-splitter-default="240"
    >
      <div class="plugin-brand">
        <div class="plugin-brand-icon">
          <Icon :name="brand.icon || 'icon:package'" />
        </div>
        <div class="plugin-brand-text">
          <div class="plugin-brand-title">{{ sidebarBrandTitle }}</div>
          <div class="plugin-brand-sub">{{ sidebarBrandSubtitle }}</div>
        </div>
      </div>

      <nav class="plugin-nav obx-scroll">
        <template v-for="section in sidebarSections" :key="section.key">
          <template v-if="section.kind === 'nav'">
            <div
              v-if="section.group.section || section.group.headerAction"
              class="plugin-nav-head"
            >
              <button
                v-if="section.group.section && section.group.collapsible"
                type="button"
                class="plugin-nav-label plugin-nav-label--collapsible"
                :aria-expanded="isGroupCollapsed(section.group) ? 'false' : 'true'"
                @click="toggleNavGroup(section.group)"
              >
                <Icon
                  name="icon:chevron-down"
                  class="plugin-nav-chevron"
                  :class="{ 'is-collapsed': isGroupCollapsed(section.group) }"
                />
                <span>{{ section.group.section }}</span>
              </button>
              <div v-else-if="section.group.section" class="plugin-nav-label">{{ section.group.section }}</div>
              <button
                v-if="section.group.headerAction"
                type="button"
                class="plugin-nav-action"
                :title="navActionTitle(section.group.headerAction)"
                :aria-label="navActionTitle(section.group.headerAction)"
                :data-nav-action="navActionId(section.group.headerAction)"
                @click="onNavAction(section.group.key, section.group.headerAction)"
              >
                <Icon
                  v-if="navActionIcon(section.group.headerAction)"
                  :name="navActionIcon(section.group.headerAction)"
                />
                <span v-else aria-hidden="true">+</span>
              </button>
            </div>
            <template v-if="!isGroupCollapsed(section.group)">
              <button
                v-for="item in section.group.items"
                :key="item.id"
                type="button"
                class="obx-nav-item plugin-nav-item"
                :class="{ active: activeView === item.id }"
                :data-view-id="item.id"
                @click="selectNav(item.id)"
              >
                <Icon v-if="item.icon" :name="item.icon" />
                <span class="plugin-nav-text">{{ item.label }}</span>
                <span v-if="item.meta" class="plugin-nav-meta">{{ item.meta }}</span>
                <span
                  v-if="badgeFor(item)"
                  class="plugin-nav-count"
                  :data-variant="item.badgeVariant || 'default'"
                >{{ badgeFor(item) }}</span>
              </button>
            </template>
          </template>
          <PluginExtensions
            v-else
            :plugin="plugin.name"
            :title="chrome.extensions?.title"
            :active-id="activeExtensionId"
            @open="onOpenExtension"
          />
        </template>
      </nav>

      <div
        v-if="showStatus"
        class="plugin-status"
        :class="{ 'plugin-status--rich': statusRich }"
        :data-status-kind="statusKind"
      >
        <template v-if="statusItems.length && statusRich">
          <div
            v-for="item in statusItems"
            :key="item.id"
            class="plugin-status-row"
            :data-status-item="item.id"
          >
            <div class="plugin-status-main">
              <div class="plugin-status-head">
                <span class="plugin-status-dot" :data-state="item.state || 'idle'"></span>
                <span class="plugin-status-text" :title="item.text">{{ item.text }}</span>
              </div>
              <div v-if="item.subtext" class="plugin-status-sub" :title="item.subtext">{{ item.subtext }}</div>
            </div>
            <div v-if="item.actions && item.actions.length" class="plugin-status-actions">
              <button
                v-for="act in item.actions"
                :key="act.id"
                type="button"
                class="btn btn-sm plugin-status-btn"
                :class="{
                  'btn-primary': act.variant === 'primary',
                  'btn-danger': act.variant === 'danger',
                }"
                @click="onStatusAction(item.id, act)"
              >{{ act.label }}</button>
            </div>
          </div>
        </template>
        <template v-else-if="statusItems.length">
          <span v-for="item in statusItems" :key="item.id" class="plugin-status-item">
            <span class="plugin-status-dot" :data-state="item.state || 'idle'"></span>
            <span class="plugin-status-text" :title="item.text">{{ item.text }}</span>
          </span>
        </template>
        <template v-else>
          <span v-if="statusEq" class="plugin-eq" aria-hidden="true">
            <i v-for="bar in 4" :key="bar" :style="{ '--plugin-eq-bar': bar }"></i>
          </span>
          <span v-else class="plugin-status-dot" :data-state="ui.status.state"></span>
          <span class="plugin-status-text" :title="ui.status.text">{{ ui.status.text }}</span>
        </template>
      </div>
      <div v-if="ui.modalOpen" class="plugin-chrome-dim" aria-hidden="true" @click="onModalDimClick"></div>
    </aside>

    <div class="plugin-main">
      <div
        ref="toolbarRef"
        class="plugin-toolbar"
        :class="{
          'is-compact': toolbarCompact,
          'is-tight': toolbarTight,
          'is-ultra': toolbarUltra,
        }"
      >
        <div v-if="leadingActions.length" ref="leadingRef" class="plugin-leading">
          <button
            v-for="action in leadingActions"
            :key="'leading:' + action.id"
            type="button"
            class="btn"
            :class="actionClass(action)"
            :disabled="action.disabled"
            :title="action.label"
            :aria-label="action.label"
            @click="runAction(action)"
          >
            <Icon v-if="action.icon" :name="action.icon" />
            {{ action.label }}
          </button>
        </div>
        <div class="plugin-heading">
          <div class="plugin-title">{{ titleOverride || ui.title }}</div>
          <div class="plugin-sub" :title="titleOverride ? '' : ui.subtitle">
            {{ titleOverride ? '' : ui.subtitle }}
          </div>
        </div>
        <div ref="actionsRef" class="plugin-actions">
          <template v-if="nativeOpen">
            <button
              v-for="action in (nativeActions || []).filter(item => item.visible !== false)"
              :key="action.id + ':' + action.label"
              type="button"
              class="btn"
              :class="{
                'btn-primary': action.variant === 'primary',
                'btn-danger': action.variant === 'danger',
                active: !!action.active,
              }"
              :disabled="action.disabled"
              @click="emit('native-action', { id: action.id, payload: action.payload })"
            >
              <Icon v-if="action.icon" :name="action.icon" />
              {{ action.label }}
            </button>
          </template>
          <template v-else>
            <div
              v-if="showSearch"
              ref="searchRef"
              class="plugin-search-wrap"
              :class="{ 'is-open': searchExpanded }"
            >
              <button
                type="button"
                class="btn plugin-search-toggle"
                aria-label="搜索"
                :aria-expanded="searchExpanded ? 'true' : 'false'"
                @click="toggleSearch"
              >
                <Icon name="icon:search" />
              </button>
              <div class="search-field plugin-search">
                <span class="search-field-icon"><Icon name="icon:search" /></span>
                <input
                  v-model="query"
                  type="text"
                  :placeholder="search.placeholder"
                  autocomplete="off"
                  @input="onQueryInput"
                  @keydown.esc.prevent="searchExpanded = false"
                >
              </div>
            </div>
            <div v-if="chrome.freshness" ref="freshnessRef" class="plugin-freshness"></div>
            <template v-for="(action, index) in trailingActions" :key="action.id + ':' + index">
              <span
                v-if="action.kind === 'text'"
                :data-action-index="index"
                class="plugin-action-text"
              >{{ action.label }}</span>
              <span
                v-else-if="action.kind === 'badge'"
                :data-action-index="index"
                class="plugin-action-badge"
              >{{ action.label }}</span>
              <button
                v-else-if="visibleActionIndexes.includes(index)"
                :data-action-index="index"
                type="button"
                class="btn"
                :class="actionClass(action)"
                :disabled="action.disabled"
                :title="action.label"
                :aria-label="action.label"
                @click="runAction(action)"
              >
                <Icon v-if="action.icon" :name="action.icon" />
                <span
                  v-if="action.iconOnly && action.icon"
                  class="plugin-action-label-sr"
                  aria-hidden="true"
                >{{ action.label }}</span>
                <template v-else>{{ action.label }}</template>
              </button>
            </template>
            <div
              v-if="overflowActionIndexes.length"
              ref="moreRef"
              class="plugin-more"
              @focusout="onMoreFocusOut"
            >
              <button
                ref="moreButtonRef"
                type="button"
                class="btn plugin-more-btn"
                aria-haspopup="menu"
                :aria-expanded="menuOpen ? 'true' : 'false'"
                aria-label="更多操作"
                @click="toggleMore"
                @keydown.esc.prevent.stop="closeMore()"
              >
                <span class="plugin-more-label">更多</span>
                <Icon name="icon:chevron-down" />
              </button>
              <div
                v-if="menuOpen"
                ref="menuRef"
                class="plugin-more-menu"
                role="menu"
                tabindex="-1"
                @keydown="onMoreKeydown"
              >
                <button
                  v-for="actionIndex in overflowActionIndexes"
                  :key="'more:' + actionIndex"
                  type="button"
                  class="btn plugin-more-item"
                  :class="actionClass(trailingActions[actionIndex])"
                  role="menuitem"
                  :disabled="trailingActions[actionIndex].disabled"
                  :aria-pressed="trailingActions[actionIndex].active ? 'true' : undefined"
                  @click="runOverflowAction(actionIndex)"
                >
                  <Icon v-if="trailingActions[actionIndex].icon" :name="trailingActions[actionIndex].icon" />
                  {{ trailingActions[actionIndex].label }}
                </button>
              </div>
            </div>
          </template>
        </div>
        <div v-if="ui.modalOpen" class="plugin-chrome-dim" aria-hidden="true" @click="onModalDimClick"></div>
      </div>
      <div
        ref="measureRef"
        class="plugin-actions plugin-actions-measure"
        :class="{
          'is-compact': toolbarCompact,
          'is-tight': toolbarTight,
          'is-ultra': toolbarUltra,
        }"
        aria-hidden="true"
      >
        <template v-for="item in measureCandidates" :key="'measure:' + item.index">
          <button
            type="button"
            class="btn"
            :class="{ 'plugin-action-icon': !!(item.action.iconOnly && item.action.icon) }"
            :data-measure-action="item.index"
            tabindex="-1"
          >
            <Icon v-if="item.action.icon" :name="item.action.icon" />
            <span
              v-if="item.action.iconOnly && item.action.icon"
              class="plugin-action-label-sr"
              aria-hidden="true"
            >{{ item.action.label }}</span>
            <template v-else>{{ item.action.label }}</template>
          </button>
        </template>
        <button
          ref="moreMeasureRef"
          type="button"
          class="btn plugin-more-btn"
          tabindex="-1"
          aria-hidden="true"
        >
          <span class="plugin-more-label">更多</span>
          <Icon name="icon:chevron-down" />
        </button>
      </div>
      <div class="plugin-content">
        <slot />
      </div>
    </div>
  </div>
</template>

<style scoped>
.plugin-nav-head {
  display: flex;
  align-items: center;
  gap: 4px;
  min-width: 0;
}
.plugin-nav-head > .plugin-nav-label {
  flex: 1 1 0;
  width: auto;
  min-width: 0;
}
.plugin-nav-action {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  padding: 0;
  border: 1px solid transparent;
  border-radius: var(--radius-sm, 6px);
  background: transparent;
  color: var(--text-secondary);
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
}
.plugin-nav-action:hover {
  color: var(--text-primary);
  background: var(--bg-hover);
  border-color: var(--border);
}
.plugin-nav-action:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
.plugin-nav-action .obx-icon {
  width: 14px;
  height: 14px;
}

/* 迷你 EQ：媒体播放器在 `status.kind = eq-text` 且播放中（state=ok）时用四柱动画
   代替状态点。四根柱子的高度与相位各不相同，看起来才像在跳；柱子颜色跟随成功态，
   与 `state=ok` 的绿点保持同一套语义。 */
.plugin-eq {
  display: inline-flex;
  align-items: flex-end;
  gap: 2px;
  width: 18px;
  height: 14px;
  flex: 0 0 auto;
}
.plugin-eq i {
  width: 3px;
  height: 100%;
  border-radius: 1px;
  background: var(--success);
  transform-origin: bottom;
  animation: plugin-eq-bounce 0.9s ease-in-out infinite;
  animation-delay: calc(var(--plugin-eq-bar) * -0.18s);
}
.plugin-eq i:nth-child(1) { height: 45%; }
.plugin-eq i:nth-child(2) { height: 90%; }
.plugin-eq i:nth-child(3) { height: 65%; }
.plugin-eq i:nth-child(4) { height: 80%; }
@keyframes plugin-eq-bounce {
  0%, 100% { transform: scaleY(0.35); }
  50% { transform: scaleY(1); }
}
@media (prefers-reduced-motion: reduce) {
  .plugin-eq i { animation: none; transform: scaleY(0.6); }
}
</style>
