// group-mesh v2 三侧栏协议上报、统一刷新与共享项用量展示无头回归用例。
//
// 验证：
//   1. 首屏渲染上报三侧栏 cubby:chrome（rail 空间轨、brand 动态标题、statusItems 动作状态栏与 nav 徽标）；
//   2. 切回前台（onShow）按全部共享根触发 Freshness.sync('group-mesh', '')；
//   3. 同步报告有变化（含 new_dirs / vanished_dirs / verify）才重读 get_status，紧跟的 refresh 回声只重读一次；
//   4. 空间图标轨切换（chrome:rail-select）与成员侧栏开关（members）正确流转；
//   5. 文件共享面板正确渲染本机共享文件夹的用量与文件数。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

import { createDom } from './dom_stub.mjs';
import { loadShellScripts } from './shell_scripts.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..', '..');
const FRONTEND = path.join(ROOT, 'plugins', 'group-mesh', 'frontend');

const tick = (ms = 5) => new Promise((resolve) => setTimeout(resolve, ms));
const check = (name, ok, detail = '') => {
  assert.ok(ok, `${name}${detail ? `：${detail}` : ''}`);
  console.log(`ok - ${name}`);
};

const ELEMENT_IDS = [
  'app', 'gm-banners', 'error-banner', 'error-banner-text', 'btn-dismiss-error',
  'legacy-banner', 'btn-dismiss-legacy', 'pair-requests-banner', 'conflict-banner',
  'pending-join-banner', 'join-wait-banner', 'onboarding-stage', 'onboarding-body',
  'workspace-stage', 'gm-content', 'gm-panels', 'panel-overview', 'panel-files', 'panel-diagnostics',
  'overview-space-name', 'overview-role-badge', 'overview-hero-actions', 'overview-tun-strip',
  'overview-announcement', 'services-count-badge', 'btn-open-publish-service', 'services-body',
  'local-shares-body', 'btn-refresh-local-shares', 'share-id-input', 'share-path-input',
  'btn-browse-share-dir', 'share-read-select', 'share-write-select', 'btn-add-share',
  'remote-cache-summary', 'btn-clear-remote-cache', 'btn-refresh-peers', 'remote-transfer-status',
  'remote-peers-list', 'remote-breadcrumb', 'remote-entries-body',
  'account-diag-actions', 'account-diag-body', 'tun-diag-actions', 'tun-diag-body',
  'governance-actions', 'governance-body', 'history-body',
  'member-drawer', 'member-drawer-title', 'btn-close-members', 'member-drawer-body',
  'space-hub-modal', 'tab-create-space', 'tab-join-space', 'pane-create-space', 'pane-join-space',
  'create-space-name', 'create-space-subnet', 'join-space-invite', 'btn-cancel-space-hub', 'btn-submit-space-hub',
  'invite-modal', 'invite-ttl-input', 'invite-uses-wrap', 'invite-max-uses', 'invite-auto-wrap',
  'invite-auto-checkbox', 'btn-generate-invite', 'invite-output-text', 'btn-close-invite', 'btn-copy-invite',
  'announcement-modal', 'edit-space-name-wrap', 'edit-space-name-input', 'edit-announcement-input',
  'btn-close-announcement', 'btn-save-announcement',
  'service-modal', 'service-name-input', 'service-port-input', 'service-kind-select',
  'btn-close-service', 'btn-submit-service',
  'pair-modal', 'pair-code-output', 'btn-cancel-pair-offer', 'btn-close-pair', 'btn-copy-pair',
  'recovery-modal', 'recovery-passphrase-input', 'btn-generate-recovery-kit', 'recovery-output-wrap',
  'recovery-kit-output', 'btn-close-recovery', 'btn-copy-recovery',
  'upload-modal', 'upload-target-hint', 'upload-local-input', 'upload-remote-input',
  'upload-overwrite-checkbox', 'btn-close-upload', 'btn-submit-upload',
  'mirror-modal', 'mirror-target-hint', 'mirror-dest-input', 'btn-browse-mirror-dir',
  'btn-close-mirror', 'btn-submit-mirror',
];

const SID_A = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa';
const SID_B = 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb';

function makeStatus(overrides = {}) {
  const spaceA = {
    id: SID_A,
    name: '我的设备',
    icon: 'monitor',
    subnet: '100.88.14.0/24',
    subnet_epoch: 0,
    role: 'owner',
    policy_version: 1,
    disbanded: false,
    heads: ['h1'],
    version: 1,
    conflicted: false,
    owner_account: 'acct_alice',
    member_count: 1,
    device_count: 1,
    pending_count: 0,
    tun_desired: true,
    tun_effective: true,
    announcement: '多设备互联空间',
  };
  const spaceB = {
    id: SID_B,
    name: '周末联机房',
    icon: '',
    subnet: '10.140.2.0/24',
    subnet_epoch: 0,
    role: 'owner',
    policy_version: 1,
    disbanded: false,
    heads: ['h2'],
    version: 1,
    conflicted: false,
    owner_account: 'acct_alice',
    member_count: 2,
    device_count: 2,
    pending_count: 1,
    tun_desired: false,
    tun_effective: false,
    announcement: '',
  };
  return {
    success: true,
    revision: 1,
    epoch: 'ep1',
    account: {
      initialized: true,
      account_pub: 'acct_alice',
      name: 'Alice',
      primary: true,
      role: 'primary',
      device_id: 'dev_1111222233334444',
      device_key: 'dkey_alice_pc',
      device_name: 'Alice-PC',
      protector: { tier: 'dpapi' },
    },
    spaces: [spaceA, spaceB],
    space: spaceA,
    roster: {
      space_id: SID_A,
      name: '我的设备',
      subnet: '100.88.14.0/24',
      members: [{
        account_pub: 'acct_alice',
        name: 'Alice',
        devices: [{ device_key: 'dkey_alice_pc', device_name: 'Alice-PC', vip: '100.88.14.1' }],
      }],
    },
    policy: { space_id: SID_A, version: 1, owner_account: 'acct_alice', disbanded: false, roles: [] },
    roles: [],
    role_assignments: {},
    role_head_id: 'h1',
    pending_requests: [],
    pair_requests: [],
    services: [{
      id: 'svc_1', name: 'Terraria', port: 7777, kind: 'game',
      space_id: SID_A, device_key: 'dkey_alice_pc', device_name: 'Alice-PC',
      host: '100.88.14.1', vip: '100.88.14.1', published: true,
    }],
    local_shares: [{
      share_id: 'photos', path: 'D:/Photos', acl: { read: 'group', write: 'owner' },
      available: true, file_count: 42, used_bytes: 1572864,
    }],
    join: null,
    conflicts: null,
    capabilities: {
      can_write_roster: true, can_approve: true, can_reject: true,
      can_edit_announcement: true, can_remove_member: true, can_issue_auto: true,
      can_manage_roles: true, can_resolve_conflict: false, can_rotate_subnet: true,
      can_publish_service: true, can_toggle_tun: true, can_pair_devices: true,
    },
    tun: {
      daemon: { available: true, running: true, data_plane_pq: true, interface_name: 'cubby0', virtual_spaces: [] },
      service: { supported: true, installed: true, running: true, status_text: '服务运行中' },
      local: { tun_role: 'dynamic', active_spaces: 1 },
    },
    node: { running: true, listening: '[::]:19443' },
    legacy_unused: false,
    ...overrides,
  };
}

function bootHarness(options = {}) {
  const { document, makeEl } = createDom();
  const messages = [];
  const calls = [];
  const lifecycle = { show: [], hide: [], dispose: [] };
  const freshnessCalls = [];
  const windowListeners = {};
  const statuses = options.statuses || [makeStatus()];
  let statusIdx = 0;

  ELEMENT_IDS.forEach((id) => {
    const node = makeEl('div');
    node.id = id;
  });
  // 设置三频道面板的 data-panel 与 data-title
  const panelMeta = [
    ['panel-overview', 'overview', '空间大厅', '空间公告'],
    ['panel-files', 'files', '文件共享', '共享目录'],
    ['panel-diagnostics', 'diagnostics', '网络与诊断', '安全诊断'],
  ];
  const panelsRoot = document.getElementById('gm-panels');
  panelMeta.forEach(([id, key, title, sub]) => {
    const p = document.getElementById(id);
    p.setAttribute('data-panel', key);
    p.setAttribute('data-title', title);
    p.setAttribute('data-sub', sub);
    panelsRoot.appendChild(p);
  });
  document.querySelector = (sel) => {
    const m = /^#gm-panels > \.gm-panel\[data-panel="([^"]+)"\]$/.exec(sel);
    if (m) {
      return panelMeta.map(([id]) => document.getElementById(id))
        .find((n) => n.getAttribute('data-panel') === m[1]) || null;
    }
    return null;
  };
  document.querySelectorAll = (sel) => {
    if (sel === '#gm-panels > .gm-panel') {
      return panelMeta.map(([id]) => document.getElementById(id));
    }
    return [];
  };

  const origin = 'http://127.0.0.1:18080';
  const parent = { postMessage(payload) { messages.push(payload); } };
  const sandbox = {
    console,
    setTimeout, clearTimeout, setInterval, clearInterval,
    document,
    navigator: { clipboard: { writeText: () => Promise.resolve() } },
    location: { origin, href: `${origin}/plugins/group-mesh/frontend/index.html?content=1` },
    Utils: { escapeHtml: (v) => String(v == null ? '' : v) },
    Icons: { html: () => '' },
    Toast: { success() {}, error() {} },
    confirmDialog: async () => true,
    PluginLifecycle: {
      onShow(fn) { lifecycle.show.push(fn); },
      onHide(fn) { lifecycle.hide.push(fn); },
      onDispose(fn) { lifecycle.dispose.push(fn); },
    },
    Freshness: {
      sync(plugin, scope) {
        freshnessCalls.push({ plugin, scope });
        const rep = options.report ? options.report() : { action: 'sync', added: 0, changed: 0, removed: 0 };
        return Promise.resolve(rep);
      },
    },
    Bridge: {
      call(method, args) {
        calls.push({ method, args });
        if (method === 'get_status') {
          const st = statuses[Math.min(statusIdx, statuses.length - 1)];
          statusIdx += 1;
          return Promise.resolve(st);
        }
        if (method === 'list_peers') {
          return Promise.resolve({ success: true, peers: [] });
        }
        if (method === 'remote_cache') {
          return Promise.resolve({ success: true, items: [], total_bytes: 0 });
        }
        if (method === 'wait_changed') {
          return new Promise(() => {}); // 挂起长轮询，防止在单测中循环刷调用
        }
        return Promise.resolve({ success: true });
      },
    },
  };
  sandbox.window = sandbox;
  sandbox.parent = parent;
  sandbox.addEventListener = (type, fn) => {
    (windowListeners[type] = windowListeners[type] || []).push(fn);
  };
  sandbox.removeEventListener = () => {};

  vm.createContext(sandbox);
  loadShellScripts(sandbox, ['chrome-client.js']);
  vm.runInContext(fs.readFileSync(path.join(FRONTEND, 'js', 'files.js'), 'utf8'), sandbox,
    { filename: 'plugins/group-mesh/frontend/js/files.js' });
  // 内容页脚本按 index.html 的声明顺序装载；本用例不加载 files/chat*/lan，保留其未接线的退路。
  const indexHtml = fs.readFileSync(path.join(FRONTEND, 'index.html'), 'utf8');
  const appScripts = Array.from(indexHtml.matchAll(/<script\s+src="js\/([^"]+)"/g))
    .map((m) => m[1])
    .filter((name) => name !== 'files.js' && name !== 'lan.js' && !name.startsWith('chat'));
  for (const name of appScripts) {
    vm.runInContext(
      fs.readFileSync(path.join(FRONTEND, 'js', name), 'utf8'),
      sandbox,
      { filename: `plugins/group-mesh/frontend/js/${name}` },
    );
  }

  return {
    document, messages, calls, lifecycle, freshnessCalls,
    lastChrome() {
      for (let i = messages.length - 1; i >= 0; i -= 1) {
        if (messages[i] && messages[i].type === 'cubby:chrome') return messages[i];
      }
      return null;
    },
    send(data) {
      (windowListeners.message || []).slice().forEach((fn) => fn({ origin, source: parent, data }));
    },
    statusCalls() { return calls.filter((c) => c.method === 'get_status'); },
  };
}

// 1. 首屏三侧栏 chrome 上报与本机共享用量展示
{
  const env = bootHarness();
  await tick(20);
  const chrome = env.lastChrome();
  check('上报 cubby:chrome', Boolean(chrome));
  check('空间图标轨包含 2 个空间与底部动作', chrome.rail && chrome.rail.items.length === 2 && chrome.rail.footerAction.id === 'add-space');
  check('品牌栏同步当前空间名与子网', chrome.brand.title === '我的设备' && chrome.brand.subtitle === '100.88.14.0/24');
  check('状态栏上报多行 statusItems 与快捷动作', Array.isArray(chrome.statusItems) && chrome.statusItems.length === 2 && chrome.statusItems[0].actions.length === 2);
  check('频道徽标键合法（overview / files）', chrome.badges.overview === '1' && chrome.badges.files === '1');

  const sharesHtml = env.document.getElementById('local-shares-body').innerHTML;
  check('共享目录展示文件数与容量', sharesHtml.includes('42 个文件') && sharesHtml.includes('1.5 MiB'));
}

// 2. 统一刷新：onShow 被动同步、零变化跳过重读、回声去重
{
  let currentReport = { action: 'sync', added: 0, changed: 0, removed: 0 };
  const env = bootHarness({ report: () => currentReport });
  await tick(20);
  const baseCount = env.statusCalls().length;

  // onShow 零变化不重读
  env.lifecycle.show.forEach((fn) => fn());
  await tick(20);
  check('onShow 触发 Freshness.sync', env.freshnessCalls.length === 1 && env.freshnessCalls[0].plugin === 'group-mesh');
  check('零变化不重读 get_status', env.statusCalls().length === baseCount);

  // cubby:freshness 报告目录集合变化 + 紧跟 refresh 回声 -> 只重读一次
  const dirChanged = { action: 'sync', added: 0, changed: 0, removed: 0, new_dirs: ['D:/Photos/2026'] };
  env.send({ type: 'cubby:freshness', report: dirChanged });
  env.send({ type: 'cubby:action', action: 'refresh', payload: { plugin: 'group-mesh', report: dirChanged } });
  await tick(20);
  check('目录变化 + refresh 回声去重只重读一次', env.statusCalls().length === baseCount + 1);
}

// 3. 空间图标轨切换（chrome:rail-select）与右侧成员侧栏切换（members）
{
  const env = bootHarness();
  await tick(20);
  env.send({ type: 'cubby:action', action: 'chrome:rail-select', payload: { id: SID_B } });
  await tick(20);
  const lastStatusCall = env.statusCalls()[env.statusCalls().length - 1];
  check('点击空间轨按新 space_id 请求 get_status', lastStatusCall.args.space_id === SID_B);

  const drawer = env.document.getElementById('member-drawer');
  check('成员侧栏默认收起', drawer.hidden === true);
  env.send({ type: 'cubby:action', action: 'members' });
  await tick(10);
  check('顶栏 members 动作展开按人聚合成员侧栏', drawer.hidden === false && env.lastChrome().actions.members.active === true);
}

// 4. 空间治理只展示身份入口，不再出现按人勾选的旧管理员委派
{
  const governanceStatus = makeStatus({
    roster: {
      space_id: SID_A,
      name: '我的设备',
      subnet: '100.88.14.0/24',
      members: [
        {
          account_pub: 'acct_alice',
          name: 'Alice',
          devices: [{ device_key: 'dkey_alice_pc', device_name: 'Alice-PC', vip: '100.88.14.1' }],
        },
        {
          account_pub: 'acct_bob',
          name: 'Bob',
          devices: [{ device_key: 'dkey_bob_pc', device_name: 'Bob-PC', vip: '100.88.14.2' }],
        },
      ],
    },
    policy: {
      space_id: SID_A,
      version: 2,
      owner_account: 'acct_alice',
      disbanded: false,
      roles: [{
        role_id: 'admin',
        name: '管理员',
        kind: 'permission',
        permissions: ['manage_channels', 'manage_network'],
        color: '#f59e0b',
        icon: '🛡️',
        position: 10,
      }],
    },
    roles: [{
      role_id: 'admin',
      name: '管理员',
      kind: 'permission',
      permissions: ['manage_channels', 'manage_network'],
      color: '#f59e0b',
      icon: '🛡️',
      position: 10,
      member_accounts: ['acct_bob'],
    }],
    role_assignments: { acct_bob: ['admin'] },
  });
  const env = bootHarness({ statuses: [governanceStatus] });
  await tick(20);
  const html = env.document.getElementById('governance-body').innerHTML;
  check(
    '空间治理展示身份组权限管理与角色标签管理入口',
    html.includes('data-open-identity-groups="1"')
      && html.includes('data-open-member-roles="1"')
      && html.includes('身份组权限管理')
      && html.includes('角色标签管理')
      && !html.includes('data-admin-acct'),
  );
}

console.log('group_mesh_freshness: ALL PASSED');
process.exit(0);
