/**
 * 插件 chrome 协议（`cubby:*`）的类型声明。
 *
 * 实现是 plugin-chrome-protocol.js：纯 JS 才能被 Node 直接 import 做无头断言，
 * 且不需要 `--experimental-strip-types`。与 plugin-url.js / plugin-visibility.js
 * 是同一种分工。
 */
import type { PluginChromeNavHeaderAction, PluginChromeState } from './plugin-loader'

/** 壳接受的插件 chrome 消息类型；每一项都必须在 App.vue 里有处理分支 */
export declare const PLUGIN_CHROME_MESSAGE_TYPES: readonly string[]

/** 消息体是不是壳认识的 chrome 消息（未登记类型一律 false） */
export declare function isPluginChromeMessage(data: unknown): boolean

/** 壳 → 内容页的刷新事件类型（带作用域与后端报告） */
export declare const FRESHNESS_EVENT: string

/** `cubby:freshness` 的消息体；`report` 是后端报告的透传 */
export interface FreshnessEvent {
  readonly [key: string]: unknown
  type: string
  plugin: string
  scope: string
  report: Record<string, unknown> | null
}

/** 构造一条 `cubby:freshness` 消息（`report` 非对象时按 null 处理） */
export declare function buildFreshnessEvent(
  plugin: string,
  scope: string,
  report: unknown,
): FreshnessEvent

/** `freshness_scope` 的长度上限 */
export declare const FRESHNESS_SCOPE_MAX: number

/**
 * 归一化内容页上报的同步作用域，结果与引擎 `FsSource.scope_start` 解释一致：
 * 去首尾 `/`、折叠重复 `/`、丢掉 `.` 段，空串表示全部根；非字符串、超长、
 * 含 `..` 段、反斜杠 / 盘符 / UNC 返回 `null`（非法值由调用方落成空串，不保留旧值）。
 */
export declare function normalizeFreshnessScope(value: unknown): string | null

/** 一条 `cubby:action` 消息；`payload` 只在实际给了值时出现 */
export interface ActionEvent {
  readonly [key: string]: unknown
  type: string
  action: string
  payload?: unknown
}

/** 构造一条 `cubby:action` 消息（`payload` 为 `undefined` 时不带该字段） */
export declare function buildActionEvent(action: string, payload?: unknown): ActionEvent

/** 一次被动同步的决策结果：发给谁、用哪个作用域 */
export interface FreshnessSyncTarget {
  controller: { autoSync: (scope?: string) => void }
  scope: string
}

/**
 * 计算一次被动同步的目标；`controller` 不可用或 `options.blocked` 时返回 `null`
 * （`blocked` 用于 native 面板打开、内容 iframe 被隐藏的时段）。
 */
export declare function freshnessSyncTarget(
  controller: unknown,
  scope: unknown,
  options?: { blocked?: boolean },
): FreshnessSyncTarget | null

/** 刷新事件的作用域：优先报告自己的 `scope`，否则回落到当前值 */
export declare function freshnessEventScope(report: unknown, fallback: unknown): string

/** 「拿不到统一刷新概览」的说明文案：403 / 管理员错误与旧内核分开表述 */
export declare function freshnessOverviewErrorText(error: unknown): string

/** `rail.items` 单次上报的条数上限 */
export declare const RAIL_ITEMS_MAX: number

/** 导航分组头动作 id 的合法形状（`^[a-z0-9-]{1,32}$`） */
export declare const NAV_HEADER_ACTION_ID_RE: RegExp

/**
 * 归一化导航分组头动作：`id` 必须匹配 `^[a-z0-9-]{1,32}$`，`title` 去空白后
 * 1..64 字符，`icon` 若提供则仅接受 `icon:<name>`；非法输入返回 null。
 */
export declare function normalizeNavHeaderAction(
  value: unknown,
): PluginChromeNavHeaderAction | null

/**
 * 把一条 `cubby:chrome` 补丁并进当前状态，返回新状态（不修改入参）：
 * 字符串字段覆盖、brand 侧栏标题覆盖、rail 整份替换、badges 整份替换并丢空值、
 * actions/nav/search 按键合并（nav 组 patch 整组替换，headerAction null / 省略清除）、
 * status 缺省回退、statusItems 只接受数组。
 */
export declare function mergeChromeState(
  state: PluginChromeState,
  data: Record<string, unknown>,
): PluginChromeState
