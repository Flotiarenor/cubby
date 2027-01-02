"""group-mesh M2-C 聊天与诚实状态的真实浏览器端到端用例（无跳过门禁目标）。

覆盖：
  - 动态文字频道导航（chat:general / 自定义频道 / 归档频道隐藏 / 未读徽标）；
  - 头部动作 headerAction 的有权限出现与无权限省略，以及 chrome:nav-action 打开新建弹窗；
  - 切换空间时当前 chat:<id> 不存在于新空间，自动回退 chat:general 并上报 view；
  - Enter 发送消息、Shift+Enter 与 IME composing 不误发、未读已读同步；
  - XSS 纯文本渲染：消息正文、频道名、附件名中的标记被转义，链接只允许 http/https；
  - 零假绿点：成员抽屉与文件共享成员列表不出现 gm-dot-online，使用诚实文案；
  - 局域网联机：默认仅本机 loopback、同网段可见显式警告、同网段转发二次警告、
    手动发布端口与一键复制直连地址退路、可折叠 6 步教程。

无头用例使用真实 Chrome + 真实插件页面脚本（仅 Bridge 返回受控桩数据），
不依赖已构建的 cubby-mesh-agent 或 M2-B 后端；在具备 selenium + Chrome 时
所有用例必须真实执行，不允许类内条件跳过。
"""

from __future__ import annotations

import binascii
import json
import shutil
import struct
import sys
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

PLUGIN_DIR = PROJECT_ROOT / 'plugins' / 'group-mesh' / 'frontend'
SHELL_PUBLIC = PROJECT_ROOT / 'shell' / 'frontend' / 'public' / 'shell'


def _have_selenium() -> bool:
    try:
        import selenium  # noqa: F401
        from selenium import webdriver  # noqa: F401
        return True
    except Exception:
        return False


def _have_browser() -> bool:
    from tests.harness.browser_binary import browser_binary

    return browser_binary() is not None


def wait_until(predicate, timeout: float = 6.0, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if predicate():
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False


def make_two_tone_png(width: int = 400, height: int = 200) -> bytes:
    """生成左红右蓝的测试图，用来验证取景方向确实进入裁剪结果。"""
    red = bytes((220, 42, 42))
    blue = bytes((38, 86, 220))
    rows = []
    half = width // 2
    for _ in range(height):
        rows.append(b'\x00' + red * half + blue * (width - half))
    raw = b''.join(rows)

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack('>I', len(data)) + kind + data + struct.pack(
            '>I', binascii.crc32(kind + data) & 0xFFFFFFFF
        )

    return (
        b'\x89PNG\r\n\x1a\n'
        + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
        + chunk(b'IDAT', zlib.compress(raw, 6))
        + chunk(b'IEND', b'')
    )


def shell_injection() -> str:
    parts = []
    for name in ('variables.css', 'shared.css', 'base.css', 'effects.css'):
        path = SHELL_PUBLIC / name
        if path.is_file():
            parts.append(f'<style>\n{path.read_text(encoding="utf-8")}\n</style>')
    for js_name in ('icons.generated.js', 'toast.js', 'base.js', 'dialogs.js', 'lightbox.js', 'chrome-client.js'):
        path = SHELL_PUBLIC / js_name
        if path.is_file():
            parts.append(f'<script>\n{path.read_text(encoding="utf-8")}\n</script>')
    return '\n'.join(parts)


def make_status(
    space_id: str,
    space_name: str,
    *,
    extra_spaces: list[dict[str, Any]] | None = None,
    unread_count: int = 0,
    can_manage_channels: bool = True,
    lan_discovery_enabled: bool = True,
) -> dict[str, Any]:
    space = {
        'id': space_id,
        'name': space_name,
        'icon': '',
        'subnet': '100.88.14.0/24',
        'subnet_epoch': 0,
        'role': 'owner',
        'policy_version': 1,
        'disbanded': False,
        'heads': [f'head_{space_id[:8]}'],
        'version': 2,
        'conflicted': False,
        'owner_account': 'acct_owner',
        'member_count': 2,
        'device_count': 3,
        'pending_count': 0,
        'tun_desired': True,
        'tun_effective': True,
        'announcement': '今晚八点联机',
        'lan_discovery_enabled': lan_discovery_enabled,
    }
    spaces = [space, *list(extra_spaces or [])]
    return {
        'success': True,
        'revision': 5,
        'epoch': 'e1',
        'account': {
            'initialized': True,
            'account_pub': 'acct_owner',
            'name': '阿泽',
            'primary': True,
            'role': 'primary',
            'device_id': 'dev_owner123',
            'device_key': 'dkey_owner',
            'device_name': '书房主机',
            'protector': {'tier': 'dpapi'},
        },
        'spaces': spaces,
        'space': space,
        'roster': {
            'space_id': space_id,
            'subnet': '100.88.14.0/24',
            'members': [
                {
                    'account_pub': 'acct_owner',
                    'name': '阿泽',
                    'devices': [
                        {'device_key': 'dkey_owner', 'device_name': '书房主机', 'vip': '100.88.14.1'},
                        {'device_key': 'dkey_owner_lap', 'device_name': '随身本', 'vip': '100.88.14.2'},
                    ],
                },
                {
                    'account_pub': 'acct_bob',
                    'name': '老白',
                    'devices': [
                        {'device_key': 'dkey_bob', 'device_name': '老白PC', 'vip': '100.88.14.3'},
                    ],
                },
            ],
        },
        'policy': {
            'space_id': space_id,
            'version': 1,
            'owner_account': 'acct_owner',
            'disbanded': False,
            'roles': [],
        },
        'role_assignments': {},
        'role_head_id': 'h_0',
        'pending_requests': [],
        'pair_requests': [],
        'services': [],
        'local_shares': [],
        'join': None,
        'conflicts': None,
        'capabilities': {
            'can_write_roster': True,
            'can_approve': True,
            'can_reject': True,
            'can_edit_announcement': True,
            'can_remove_member': True,
            'can_issue_auto': True,
            'can_manage_roles': True,
            'can_resolve_conflict': True,
            'can_rotate_subnet': True,
            'can_publish_service': True,
            'can_toggle_tun': True,
            'can_manage_channels': can_manage_channels,
            'can_manage_network': True,
            'can_pair_devices': True,
        },
        'tun': {
            'daemon': {'available': True, 'running': True, 'data_plane_pq': True, 'interface_name': 'cubby0'},
            'service': {'supported': True, 'installed': True, 'running': True, 'status_text': '服务运行中'},
            'local': {'tun_role': 'dynamic', 'active_spaces': 1},
        },
        'node': {'running': True, 'listening': '[::]:19443'},
        'legacy_unused': False,
        'unread_total': unread_count,
    }


def make_channel(
    channel_id: str,
    name: str,
    *,
    topic: str = '',
    archived: bool = False,
    unread_count: int = 0,
) -> dict[str, Any]:
    return {
        'channel_id': channel_id,
        'kind': 'text',
        'name': name,
        'topic': topic,
        'archived': archived,
        'created_at': 1767225600,
        'unread_count': unread_count,
    }


def make_message(
    msg_id: str,
    channel_id: str,
    body: str,
    *,
    author_account: str = 'acct_bob',
    author_device: str = 'dkey_bob',
    created_at: int = 1767225600,
    reply_to: str = '',
    attachments: list[dict[str, Any]] | None = None,
    arrival_seq: int = 1,
    attachment_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        'schema': 'cubby.chat-message/1',
        'space_id': 'a' * 32,
        'channel_id': channel_id,
        'msg_id': msg_id,
        'kind': 'text',
        'author_account': author_account,
        'author_device': author_device,
        'stream_id': 'b' * 32,
        'seq': 1,
        'prev_msg_id': '',
        'client_nonce': 'c' * 32,
        'created_at': created_at,
        'reply_to': reply_to,
        'body': body,
        'attachments': attachments or [],
        'local': {
            'arrival_seq': arrival_seq,
            'attachment_state': attachment_state or {},
        },
    }


STUB_JS = r"""
(function () {
  var T = window.__TEST;
  var _origUrl = window.Bridge && typeof window.Bridge.originalUrl === 'function'
    ? window.Bridge.originalUrl
    : function (p) { return String(p || ''); };
  window.__CALLS = [];
  window.__CHROME_POSTS = [];
  window.__TEST = T;
  window.Bridge = {
    originalUrl: _origUrl,
    callSystem: function (method) {
      var args = Array.prototype.slice.call(arguments, 1);
      window.__CALLS.push({ method: 'system:' + method, args: args });
      if (method === 'system_pick_path') {
        var picked = window.__TEST.pickedFolder || '';
        return Promise.resolve({ success: true, path: picked, error: '' });
      }
      return Promise.resolve({ success: false, error: 'unsupported' });
    },
    call: function (method, args) {
      args = args || {};
      window.__CALLS.push({ method: method, args: JSON.parse(JSON.stringify(args)) });
      var T = window.__TEST;
      if (method === 'get_status') {
        var sid = args.space_id ? String(args.space_id) : T.activeSpace;
        T.activeSpace = sid;
        var status = T.statusById[sid] || T.statusById[T.activeSpace] || T.statusById[T.initialSpace];
        return Promise.resolve(JSON.parse(JSON.stringify(status)));
      }
      if (method === 'list_channels') {
        var sid2 = String(args.space_id || '');
        var channels = (T.channelsBySpace[sid2] || []).map(function (c) {
          return JSON.parse(JSON.stringify(c));
        });
        return Promise.resolve({ success: true, channels: channels, can_manage: Boolean(T.canManage) });
      }
      if (method === 'list_messages') {
        var key = String(args.space_id || '') + ':' + String(args.channel_id || '');
        var list = (T.messagesByKey[key] || []).map(function (m) {
          return JSON.parse(JSON.stringify(m));
        });
        return Promise.resolve({ success: true, messages: list, has_more: false, next_cursor: null });
      }
      if (method === 'mark_channel_read') {
        var chs = T.channelsBySpace[String(args.space_id || '')] || [];
        for (var i = 0; i < chs.length; i += 1) {
          if (chs[i].channel_id === args.channel_id) { chs[i].unread_count = 0; }
        }
        return Promise.resolve({ success: true, unread_count: 0, unread_total: 0 });
      }
      if (method === 'send_message') {
        T.sent = T.sent || [];
        T.uploads = T.uploads || {};
        var makeSentAttachment = function (ref) {
          var up = T.uploads[String(ref.upload_id || '')] || {};
          var mime = String(up.mime || 'application/octet-stream');
          return {
            kind: mime.indexOf('image/') === 0 ? 'image' : 'file',
            name: up.name || 'attachment',
            mime: mime,
            size: Number(up.size || 0),
            sha256: ref.sha256 || up.sha256 || '',
            upload_id: ref.upload_id || ''
          };
        };
        var msg = {
          schema: 'cubby.chat-message/1',
          space_id: args.space_id,
          channel_id: args.channel_id,
          msg_id: 'm_sent_' + String(T.sent.length + 1),
          kind: 'text',
          author_account: 'acct_owner',
          author_device: 'dkey_owner',
          stream_id: 'd'.repeat(32),
          seq: T.sent.length + 1,
          prev_msg_id: '',
          client_nonce: args.client_nonce,
          created_at: 1767225700,
          reply_to: args.reply_to || '',
          body: args.body || '',
          attachments: (args.attachments || []).map(makeSentAttachment),
          local: {
            arrival_seq: 100 + T.sent.length,
            attachment_states: {}
          }
        };
        msg.attachments.forEach(function (att) {
          msg.local.attachment_states[att.sha256] = {
            state: 'pinned',
            bytes_done: att.size,
            total_bytes: att.size,
            url: ''
          };
        });
        var wire = JSON.parse(JSON.stringify(msg));
        delete wire.local;
        T.sent.push({ args: JSON.parse(JSON.stringify(args)), msg: msg });
        var mk = String(args.space_id || '') + ':' + String(args.channel_id || '');
        T.messagesByKey[mk] = (T.messagesByKey[mk] || []).concat([msg]);
        var sendResult = { success: true, message: wire, delivered_peers: ['dkey_bob'], failed_peers: [] };
        if (T.holdSend) {
          T.holdSend = false;
          return new Promise(function (resolve) {
            window.__resolveSend = function () {
              window.__resolveSend = null;
              resolve(JSON.parse(JSON.stringify(sendResult)));
            };
          });
        }
        return Promise.resolve(sendResult);
      }
      if (method === 'create_channel') {
        var sid3 = String(args.space_id || '');
        var created = {
          channel_id: 'ch_new123456',
          kind: 'text',
          name: args.name || '新频道',
          topic: args.topic || '',
          archived: false,
          created_at: 1767225600,
          unread_count: 0
        };
        T.channelsBySpace[sid3] = (T.channelsBySpace[sid3] || []).concat([created]);
        return Promise.resolve({ success: true, channel: created, roster_id: 'r_new', version: 3 });
      }
      if (method === 'update_channel') {
        var sid4 = String(args.space_id || '');
        var chs4 = T.channelsBySpace[sid4] || [];
        for (var j = 0; j < chs4.length; j += 1) {
          if (chs4[j].channel_id === args.channel_id) {
            if (typeof args.name === 'string') { chs4[j].name = args.name; }
            if (typeof args.topic === 'string') { chs4[j].topic = args.topic; }
            if (typeof args.archived === 'boolean') { chs4[j].archived = args.archived; }
          }
        }
        return Promise.resolve({ success: true, roster_id: 'r_upd', version: 4 });
      }
      if (method === 'list_peers') {
        return Promise.resolve({ success: true, peers: T.peers || [] });
      }
      if (method === 'remote_cache') {
        return Promise.resolve({ success: true, items: [], total_bytes: 0 });
      }
      if (method === 'get_space_history') {
        return Promise.resolve({ success: true, history: [] });
      }
      if (method === 'list_lan_interfaces') {
        return Promise.resolve({ success: true, interfaces: T.lanInterfaces || [] });
      }
      if (method === 'get_lan_gateway_status') {
        return Promise.resolve(JSON.parse(JSON.stringify(T.lanGateway)));
      }
      if (method === 'set_local_lan_discovery') {
        T.localLanCalls = T.localLanCalls || [];
        T.localLanCalls.push(JSON.parse(JSON.stringify(args)));
        T.lanGateway.local_settings = {
          receive_enabled: Boolean(args.receive_enabled),
          publish_host: Boolean(args.publish_host),
          interface_ipv4: String(args.interface_ipv4 || ''),
          announce_scope: args.announce_scope === 'lan' ? 'lan' : 'loopback',
          lan_share_to_subnet: Boolean(args.lan_share_to_subnet)
        };
        return Promise.resolve({
          success: true,
          local: T.lanGateway.local_settings,
          effective: true,
          state: 'ok'
        });
      }
      if (method === 'publish_manual_lan_room') {
        T.publishCalls = T.publishCalls || [];
        T.publishCalls.push(JSON.parse(JSON.stringify(args)));
        return Promise.resolve({
          success: true,
          room: {
            room_id: 'room_manual_1',
            forward_port: 51234,
            game_port: args.game_port,
            source: 'manual',
            state: 'active'
          }
        });
      }
      if (method === 'update_space_meta') {
        T.spaceMetaCalls = T.spaceMetaCalls || [];
        T.spaceMetaCalls.push(JSON.parse(JSON.stringify(args)));
        return Promise.resolve({ success: true, roster_id: 'r_lan', version: 6 });
      }
      if (method === 'get_chat_attachment_status') {
        var stMap = T.attachmentStatusBySha || {};
        var stRes = stMap[String(args.sha256 || '')];
        if (stRes) {
          return Promise.resolve(JSON.parse(JSON.stringify(stRes)));
        }
        return Promise.resolve({ success: true, state: 'cached', bytes_done: 10, total_bytes: 10 });
      }
      if (method === 'fetch_chat_attachment') {
        var fMap = T.fetchBySha || {};
        var fRes = fMap[String(args.sha256 || '')];
        if (fRes) {
          return Promise.resolve(JSON.parse(JSON.stringify(fRes)));
        }
        return Promise.resolve({ success: true, state: 'cached', bytes_done: 10, total_bytes: 10 });
      }
      if (method === 'get_chat_attachment_thumb') {
        var thMap = T.thumbBySha || {};
        var thRes = thMap[String(args.sha256 || '')];
        if (thRes) {
          return Promise.resolve(JSON.parse(JSON.stringify(thRes)));
        }
        return Promise.resolve({ success: false, code: 'not_found' });
      }
      if (method === 'save_chat_attachment') {
        return Promise.resolve({
          success: true,
          local_path: 'C:/Downloads/' + String(args.sha256 || '').slice(0, 8) + '.bin'
        });
      }
      if (method === 'chat_begin_attachment_upload') {
        T.uploads = T.uploads || {};
        var uploadId = 'up_' + String(window.__CALLS.length);
        T.uploads[uploadId] = {
          name: String(args.name || 'attachment'),
          mime: String(args.mime || 'application/octet-stream'),
          size: Number(args.total_size || 0),
          sha256: String(args.expected_sha256 || '')
        };
        return Promise.resolve({
          success: true,
          upload_id: uploadId,
          chunk_size: 262144
        });
      }
      if (method === 'chat_append_attachment_chunk') {
        if (T.holdChunk) {
          T.holdChunk = false;
          return new Promise(function (resolve) {
            window.__resolveChunk = function () {
              window.__resolveChunk = null;
              resolve({ success: true });
            };
          });
        }
        return Promise.resolve({ success: true });
      }
      if (method === 'chat_finish_attachment_upload') {
        var uploaded = (T.uploads || {})[String(args.upload_id || '')] || {};
        return Promise.resolve({
          success: true,
          attachment_ref: {
            upload_id: args.upload_id,
            sha256: String(uploaded.sha256 || 'f'.repeat(64)),
            name: String(uploaded.name || 'attachment'),
            mime: String(uploaded.mime || 'application/octet-stream'),
            size: Number(uploaded.size || 0)
          }
        });
      }
      if (method === 'chat_abort_attachment_upload') {
        return Promise.resolve({ success: true });
      }
      if (method === 'list_sticker_packs') {
        var packs = (T.stickerPacks || []).map(function (p) {
          return JSON.parse(JSON.stringify(p));
        });
        return Promise.resolve({ success: true, packs: packs });
      }
      if (method === 'import_sticker_folder') {
        var newPack = {
          pack_id: 'pack_imported_1',
          name: args.name || '导入包',
          is_default: false,
          cover_sha256: 'e'.repeat(64),
          cover_url: T.stickerSampleUrl || '',
          count: 1,
          items: [{
            sha256: 'e'.repeat(64),
            name: 'imported.png',
            mime: 'image/png',
            size: 128,
            url: T.stickerSampleUrl || ''
          }]
        };
        T.stickerPacks = (T.stickerPacks || []).concat([newPack]);
        return Promise.resolve({ success: true, pack: newPack, added: 1, skipped: 0 });
      }
      if (method === 'add_sticker_from_chat') {
        return Promise.resolve({ success: true, pack_id: 'favorites', added: true, already_exists: false });
      }
      if (method === 'remove_sticker') {
        (T.stickerPacks || []).forEach(function (p) {
          if (p.pack_id === args.pack_id) {
            p.items = (p.items || []).filter(function (i) { return i.sha256 !== args.sha256; });
            p.count = p.items.length;
          }
        });
        return Promise.resolve({ success: true });
      }
      if (method === 'delete_sticker_pack') {
        T.stickerPacks = (T.stickerPacks || []).filter(function (p) { return p.pack_id !== args.pack_id; });
        return Promise.resolve({ success: true });
      }
      if (method === 'send_sticker') {
        T.sentStickers = T.sentStickers || [];
        var smsg = {
          schema: 'cubby.chat-message/1',
          space_id: args.space_id,
          channel_id: args.channel_id,
          msg_id: 'm_sticker_' + String(T.sentStickers.length + 1),
          kind: 'text',
          author_account: 'acct_owner',
          author_device: 'dkey_owner',
          stream_id: 'd'.repeat(32),
          seq: 50 + T.sentStickers.length,
          prev_msg_id: '',
          client_nonce: args.client_nonce,
          created_at: 1767225800,
          reply_to: args.reply_to || '',
          body: '',
          attachments: [{
            kind: 'image',
            name: '__sticker__sent.png',
            mime: 'image/png',
            size: 128,
            sha256: args.sha256
          }],
          local: {
            arrival_seq: 200 + T.sentStickers.length,
            attachment_states: {}
          }
        };
        smsg.local.attachment_states[args.sha256] = {
          state: 'cached',
          bytes_done: 128,
          total_bytes: 128,
          url: T.stickerSampleUrl || ''
        };
        T.sentStickers.push(smsg);
        var smk = String(args.space_id || '') + ':' + String(args.channel_id || '');
        T.messagesByKey[smk] = (T.messagesByKey[smk] || []).concat([smsg]);
        return Promise.resolve({ success: true, message: smsg, delivered_peers: ['dkey_bob'], failed_peers: [] });
      }
      if (method === 'update_profile') {
        T.profileUpdates = T.profileUpdates || [];
        T.profileUpdates.push(JSON.parse(JSON.stringify(args)));
        return Promise.resolve({
          success: true,
          display_name: args.display_name || '',
          bio: args.bio || '',
          avatar_sha256: args.avatar_b64 ? 'b'.repeat(64) : (args.avatar_b64 === '' ? '' : 'a'.repeat(64)),
          banner_sha256: args.banner_b64 ? 'c'.repeat(64) : (args.banner_b64 === '' ? '' : 'd'.repeat(64)),
          updated_at: 1767225900
        });
      }
      if (method === 'get_avatar' || method === 'get_banner') {
        return Promise.resolve({ success: false, code: 'not_found', error: 'not found' });
      }
      if (method === 'wait_changed') {
        return new Promise(function () {});
      }
      return Promise.resolve({ success: true });
    }
  };
  window.ChromeClient.post = function (payload) {
    window.__CHROME_POSTS.push(JSON.parse(JSON.stringify(payload)));
  };
  var _origChromeCreate = window.ChromeClient.create;
  if (typeof _origChromeCreate === 'function') {
    window.ChromeClient.create = function (handlers, options) {
      var client = _origChromeCreate.call(window.ChromeClient, handlers, options);
      var _origChrome = client.chrome;
      client.chrome = function (patch) {
        window.__CHROME_POSTS.push(JSON.parse(JSON.stringify(Object.assign({ type: 'cubby:chrome' }, patch || {}))));
        return _origChrome.call(client, patch);
      };
      return client;
    };
  }
})();
"""


@unittest.skipUnless(_have_selenium(), '未安装 selenium')
@unittest.skipUnless(_have_browser(), '本机没有可用 Chrome')
class GroupMeshChatE2ETest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from selenium import webdriver

        from tests.harness.browser_binary import browser_binary

        options = webdriver.ChromeOptions()
        binary = browser_binary()
        if binary:
            options.binary_location = binary
        options.add_argument('--headless=new')
        options.add_argument('--disable-gpu')
        options.add_argument('--no-sandbox')
        options.add_argument('--window-size=1440,960')
        cls.driver = webdriver.Chrome(options=options)
        cls.driver.set_page_load_timeout(30)

    @classmethod
    def tearDownClass(cls) -> None:
        if getattr(cls, 'driver', None) is not None:
            cls.driver.quit()

    def _open_with_stub(self, test_data: dict[str, Any]) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix='cubby-gm-chat-e2e-'))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        shutil.copytree(PLUGIN_DIR / 'js', tmp / 'js')
        (tmp / 'group-mesh.css').write_text(
            (PLUGIN_DIR / 'group-mesh.css').read_text(encoding='utf-8'),
            encoding='utf-8',
        )
        # 载荷里可能含 `</script>`：内联脚本块会被它提前截断，把 `<` 转成 JS 的
        # Unicode 转义后仍是合法 JSON/JS 对象字面量，解析后得到原始字符串。
        encoded_data = json.dumps(test_data, ensure_ascii=False).replace('<', '\\u003c')
        stub_script = (
            '<script>\n'
            f'window.__TEST = {encoded_data};\n'
            f'{STUB_JS}\n'
            '</script>'
        )
        raw_html = (PLUGIN_DIR / 'index.html').read_text(encoding='utf-8')
        injected = raw_html.replace('</head>', f'{shell_injection()}\n{stub_script}\n</head>', 1)
        page = tmp / 'index.html'
        page.write_text(injected, encoding='utf-8')
        self.driver.get(page.as_uri())
        return tmp

    def _dispatch_view(self, view: str) -> None:
        self.driver.execute_script(
            "window.dispatchEvent(new MessageEvent('message', {"
            "  data: {type: 'cubby:view', view: arguments[0]},"
            "  origin: location.origin, source: window}));",
            view,
        )

    def _dispatch_action(self, action: str, payload: dict[str, Any] | None = None) -> None:
        self.driver.execute_script(
            "var payload = arguments[1] === null ? undefined : arguments[1];"
            "var data = {type: 'cubby:action', action: arguments[0]};"
            "if (payload !== undefined) data.payload = payload;"
            "window.dispatchEvent(new MessageEvent('message', {"
            "  data: data, origin: location.origin, source: window}));",
            action,
            payload,
        )

    def _calls(self, method: str) -> list[dict[str, Any]]:
        return self.driver.execute_script(
            "return (window.__CALLS || []).filter(c => c.method === arguments[0]);",
            method,
        )

    def _last_chrome_post(self) -> dict[str, Any]:
        return self.driver.execute_script(
            "var list = window.__CHROME_POSTS || [];"
            "return list.length ? JSON.parse(JSON.stringify(list[list.length - 1])) : {};"
        )

    def _base_data(self, space_id: str = 'a' * 32) -> dict[str, Any]:
        status = make_status(space_id, '联机小队')
        channels = [
            make_channel('general', '综合', topic='默认文字频道', unread_count=2),
            make_channel('ch_qa', '问答', topic='提问与解答', unread_count=1),
            make_channel('ch_arch', '旧公告', archived=True),
        ]
        messages = {
            f'{space_id}:general': [
                make_message('m_init_1', 'general', '欢迎来到空间', arrival_seq=1),
            ],
            f'{space_id}:ch_qa': [
                make_message('m_qa_1', 'ch_qa', '这里有人吗', arrival_seq=2),
            ],
        }
        return {
            'initialSpace': space_id,
            'activeSpace': space_id,
            'statusById': {space_id: status},
            'channelsBySpace': {space_id: channels},
            'messagesByKey': messages,
            'canManage': True,
            'peers': [],
            'sent': [],
            'lanInterfaces': [
                {
                    'name': '以太网',
                    'ipv4': '192.168.1.10',
                    'prefix_len': 24,
                    'subnet_cidr': '192.168.1.0/24',
                    'kind': 'lan',
                }
            ],
            'lanGateway': {
                'success': True,
                'local_settings': {
                    'receive_enabled': False,
                    'publish_host': False,
                    'interface_ipv4': '192.168.1.10',
                    'announce_scope': 'loopback',
                    'lan_share_to_subnet': False,
                },
                'interfaces': [
                    {
                        'name': '以太网',
                        'ipv4': '192.168.1.10',
                        'multicast_joined': False,
                        'loopback_seen': False,
                        'last_error': '',
                    }
                ],
                'rooms': [],
                'counters': {'rooms_total': 0},
                'last_error': '',
            },
        }

    # ------------------------------------------------------------------ 用例

    def test_dynamic_channels_unread_badges_header_action_and_space_fallback(self) -> None:
        sid1 = 'a' * 32
        sid2 = 'b' * 32
        data = self._base_data(sid1)
        status1 = make_status(sid1, '联机小队')
        status2 = make_status(
            sid2,
            '新空间',
            extra_spaces=[{
                'id': sid1,
                'name': '联机小队',
                'icon': '',
                'subnet': '100.88.14.0/24',
                'subnet_epoch': 0,
                'role': 'owner',
                'policy_version': 1,
                'disbanded': False,
                'heads': [f'head_{sid1[:8]}'],
                'version': 2,
                'conflicted': False,
                'owner_account': 'acct_owner',
                'member_count': 2,
                'device_count': 3,
                'pending_count': 0,
                'tun_desired': True,
                'tun_effective': True,
                'announcement': '',
                'lan_discovery_enabled': True,
            }],
        )
        data['statusById'] = {sid1: status1, sid2: status2}
        data['channelsBySpace'][sid2] = [
            make_channel('general', '综合', unread_count=1),
        ]
        data['messagesByKey'][f'{sid2}:general'] = [
            make_message('m_new_space', 'general', '新空间欢迎消息', arrival_seq=3),
        ]
        self._open_with_stub(data)

        def dynamic_nav_ready() -> bool:
            return bool(self.driver.execute_script(
                "return (window.__CHROME_POSTS || []).some(function (post) {"
                "  var group = post.nav && post.nav.text_channels;"
                "  return group && Array.isArray(group.items) &&"
                "    group.items.some(function (item) { return item.id === 'chat:ch_qa'; });"
                "});"
            ))

        self.assertTrue(wait_until(dynamic_nav_ready), '动态频道没有通过 cubby:chrome 上报')
        group = self.driver.execute_script(
            "var list = window.__CHROME_POSTS || [];"
            "for (var i = list.length - 1; i >= 0; i -= 1) {"
            "  var g = list[i].nav && list[i].nav.text_channels;"
            "  if (g && Array.isArray(g.items)) return g;"
            "}"
            "return null;"
        )
        self.assertIsNotNone(group)
        ids = [item['id'] for item in group['items']]
        self.assertIn('chat:general', ids)
        self.assertIn('chat:ch_qa', ids)
        self.assertNotIn('chat:ch_arch', ids, '归档频道必须从普通导航隐藏')
        badges = {item['id']: item.get('badge') for item in group['items']}
        self.assertEqual(badges.get('chat:general'), '2')
        self.assertEqual(badges.get('chat:ch_qa'), '1')
        self.assertEqual(group.get('headerAction', {}).get('id'), 'new-channel')
        self.assertEqual(group.get('headerAction', {}).get('title'), '新建频道')

        # 点击动态频道视图：共享聊天面板显示对应频道，并请求该频道消息
        self._dispatch_view('chat:ch_qa')
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var n = document.getElementById('chat-channel-name');"
            "return n && n.textContent.trim() === '问答';"
        )), '切到 chat:qa 后聊天面板未显示对应频道')
        self.assertTrue(wait_until(lambda: any(
            call['args'].get('channel_id') == 'ch_qa'
            for call in self._calls('list_messages')
        )), 'chat:qa 未请求对应频道的 list_messages')

        # headerAction -> chrome:nav-action 打开新建频道弹窗
        self._dispatch_action('chrome:nav-action', {'sectionId': 'text_channels', 'actionId': 'new-channel'})
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var m = document.getElementById('channel-modal');"
            "return Boolean(m && m.classList.contains('active'));"
        )), 'chrome:nav-action 未打开新建频道弹窗')
        self.driver.execute_script("document.getElementById('btn-cancel-channel').click();")
        self.assertTrue(wait_until(lambda: not self.driver.execute_script(
            "var m = document.getElementById('channel-modal');"
            "return Boolean(m && m.classList.contains('active'));"
        )), '关闭频道弹窗失败')

        # 切换空间：新空间没有 ch_qa -> 自动回退 chat:general 并上报 view
        self._dispatch_action('chrome:rail-select', {'id': sid2})
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var name = document.getElementById('chat-channel-name');"
            "var list = window.__CHROME_POSTS || [];"
            "var last = list.length ? list[list.length - 1] : {};"
            "return Boolean(name && name.textContent.trim() === '综合' && last.view === 'chat:general');"
        )), '切空间后未回退 chat:general 或未上报 view=chat:general')
        self.assertTrue(any(
            call['args'].get('space_id') == sid2
            for call in self._calls('list_channels')
        ), '切换空间后未重新读取新空间频道目录')

    def test_header_action_omitted_without_manage_channels(self) -> None:
        sid = 'a' * 32
        data = self._base_data(sid)
        data['statusById'][sid] = make_status(sid, '联机小队', can_manage_channels=False)
        data['canManage'] = False
        self._open_with_stub(data)

        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return (window.__CHROME_POSTS || []).some(function (post) {"
            "  var g = post.nav && post.nav.text_channels;"
            "  return g && Array.isArray(g.items) && g.items.length > 0;"
            "});"
        )), '无管理权限时仍应上报动态频道 items')
        group = self.driver.execute_script(
            "var list = window.__CHROME_POSTS || [];"
            "for (var i = list.length - 1; i >= 0; i -= 1) {"
            "  var g = list[i].nav && list[i].nav.text_channels;"
            "  if (g && Array.isArray(g.items)) return g;"
            "}"
            "return null;"
        )
        self.assertIsNotNone(group)
        self.assertFalse(
            'headerAction' in group,
            f'无 manage_channels 权限时插件不应上报 headerAction：{group}',
        )
        self.driver.execute_script("document.body.click();")

    def test_send_message_enter_shift_enter_ime_and_unread_sync(self) -> None:
        sid = 'a' * 32
        data = self._base_data(sid)
        self._open_with_stub(data)

        self._dispatch_view('chat:general')
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var n = document.getElementById('chat-channel-name');"
            "return n && n.textContent.trim() === '综合';"
        )), '未进入综合频道')
        self.assertTrue(wait_until(lambda: len(self._calls('mark_channel_read')) >= 1),
                        '进入可见频道渲染后未调用 mark_channel_read')
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var list = window.__CHROME_POSTS || [];"
            "var last = list.length ? list[list.length - 1] : {};"
            "var g = last.nav && last.nav.text_channels;"
            "if (!g || !Array.isArray(g.items)) return false;"
            "var general = g.items.filter(function (i) { return i.id === 'chat:general'; })[0];"
            "return general && !general.badge;"
        )), '阅读后未读徽标未清除')

        # Shift+Enter 不发送
        self.driver.execute_script(
            "var input = document.getElementById('chat-input');"
            "input.value = '第一行';"
            "input.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', shiftKey: true, bubbles: true}));"
        )
        time.sleep(0.15)
        self.assertEqual(len(self._calls('send_message')), 0, 'Shift+Enter 不应发送消息')

        # IME composing 回车不发送
        self.driver.execute_script(
            "var input = document.getElementById('chat-input');"
            "input.value = '组合输入中';"
            "input.dispatchEvent(new Event('compositionstart', {bubbles: true}));"
            "input.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));"
            "input.dispatchEvent(new Event('compositionend', {bubbles: true}));"
        )
        time.sleep(0.15)
        self.assertEqual(len(self._calls('send_message')), 0, 'IME composing 时回车不应发送')

        # 正常 Enter 发送
        self.driver.execute_script(
            "var input = document.getElementById('chat-input');"
            "input.value = '今晚八点开新档';"
            "input.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));"
        )
        self.assertTrue(wait_until(lambda: len(self._calls('send_message')) >= 1),
                        'Enter 未触发 send_message')
        sent_call = self._calls('send_message')[-1]['args']
        self.assertEqual(sent_call.get('space_id'), sid)
        self.assertEqual(sent_call.get('channel_id'), 'general')
        self.assertEqual(sent_call.get('body'), '今晚八点开新档')
        nonce = str(sent_call.get('client_nonce') or '')
        self.assertRegex(nonce, r'^[0-9a-f]{32}$')
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var box = document.getElementById('chat-messages');"
            "return Boolean(box && box.textContent.indexOf('今晚八点开新档') >= 0);"
        )), '发送成功的消息未显示在消息列表')
        self.assertEqual(
            self.driver.execute_script("return document.getElementById('chat-input').value;"),
            '',
            '发送成功后输入区应清空',
        )
        self.assertTrue(any(
            isinstance(call['args'].get('through_arrival_seq'), int)
            for call in self._calls('mark_channel_read')
        ), 'mark_channel_read 应携带已知最大 arrival_seq 水位')

    def test_send_success_preserves_new_draft_reply_and_attachment(self) -> None:
        sid = 'a' * 32
        data = self._base_data(sid)
        data['holdSend'] = True
        self._open_with_stub(data)
        self._dispatch_view('chat:general')
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var n = document.getElementById('chat-channel-name');"
            "return Boolean(n && n.textContent.trim() === '综合');"
        )))

        self.driver.execute_script(
            "var input = document.getElementById('chat-input');"
            "input.value = '第一条发送中';"
            "input.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return typeof window.__resolveSend === 'function';"
        )), '发送请求未被挂起，无法验证发送期间的新草稿')

        # 请求返回前继续输入下一条、选择回复对象，并上传一个新附件。
        self.driver.execute_script(
            "var input = document.getElementById('chat-input');"
            "input.value = '第二条草稿';"
            "var reply = document.querySelector('[data-chat-reply=\"m_init_1\"]');"
            "if (reply) reply.click();"
            "var fileInput = document.getElementById('chat-file-input');"
            "var dt = new DataTransfer();"
            "dt.items.add(new File([new Uint8Array([80,75,3,4,9,8,7])], 'next.zip', {type: 'application/zip'}));"
            "fileInput.files = dt.files;"
            "fileInput.dispatchEvent(new Event('change', {bubbles: true}));"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var bar = document.getElementById('chat-attachment-bar');"
            "return Boolean(bar && bar.querySelectorAll('.gm-pending-card').length === 1);"
        )), '发送期间上传完成的新附件未进入待发送区')

        self.driver.execute_script("window.__resolveSend();")
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var box = document.getElementById('chat-messages');"
            "return Boolean(box && box.textContent.indexOf('第一条发送中') >= 0);"
        )), '发送成功的消息未显示')
        state = self.driver.execute_script(
            "var input = document.getElementById('chat-input');"
            "var bar = document.getElementById('chat-attachment-bar');"
            "var reply = document.getElementById('chat-reply-bar');"
            "return {"
            "  body: input ? input.value : '',"
            "  pending: bar ? bar.querySelectorAll('.gm-pending-card').length : -1,"
            "  replyVisible: Boolean(reply && !reply.hidden),"
            "  pendingText: bar ? bar.textContent : ''"
            "};"
        )
        self.assertEqual(state['body'], '第二条草稿', '发送成功清掉了请求期间新输入的草稿')
        self.assertEqual(state['pending'], 1, '发送成功移除了请求期间新上传的附件')
        self.assertTrue(state['replyVisible'], '发送成功清掉了请求期间新选择的回复对象')
        self.assertIn('next.zip', state['pendingText'])

    def test_xss_plain_text_rendering_and_safe_links(self) -> None:
        sid = 'a' * 32
        data = self._base_data(sid)
        payload = '\'"><img src=x onerror="window.__xss=1">'
        body = (
            '<script>window.__xss=1</script> ' + payload +
            ' javascript:alert(1) data:text/html,<script>window.__xss=1</script> '
            'https://example.com/safe?q=1'
        )
        attachment = {
            'kind': 'file',
            'name': payload + '.txt',
            'mime': 'text/plain',
            'size': 12,
            'sha256': 'a' * 64,
        }
        data['channelsBySpace'][sid] = [
            make_channel('general', payload, topic=payload, unread_count=0),
        ]
        data['messagesByKey'][f'{sid}:general'] = [
            make_message('m_xss_1', 'general', body, attachments=[attachment], arrival_seq=1),
        ]
        self._open_with_stub(data)
        self._dispatch_view('chat:general')
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var box = document.getElementById('chat-messages');"
            "return Boolean(box && box.textContent.indexOf('javascript:alert(1)') >= 0);"
        )), 'XSS 用例消息未渲染')

        self.assertIsNone(self.driver.execute_script("return window.__xss;"))
        self.assertEqual(self.driver.execute_script(
            "return document.querySelectorAll('#chat-messages img').length;"
        ), 0, '消息正文或非图片附件中的标记被当成 <img> 插入')
        self.assertEqual(self.driver.execute_script(
            "return document.querySelectorAll('#chat-messages script').length;"
        ), 0, '消息正文中的 <script> 未按纯文本转义')
        anchors = self.driver.execute_script(
            "return Array.from(document.querySelectorAll('#chat-messages a')).map(function (a) {"
            "  return a.getAttribute('href') || '';"
            "});"
        )
        self.assertTrue(anchors, '合法 https 链接应渲染为可点击链接')
        for href in anchors:
            self.assertTrue(
                href.startswith(('http://', 'https://')),
                f'聊天内链接只允许 http/https，实得：{href}',
            )
        self.assertFalse(
            any('javascript:' in h or 'data:' in h for h in anchors),
            f'javascript:/data: 链接不得进入 href：{anchors}',
        )
        rendered_text = self.driver.execute_script(
            "return document.getElementById('chat-messages').textContent;"
        )
        self.assertIn(payload, rendered_text, '载荷应按纯文本可见而非消失')
        self.assertIn(payload + '.txt', rendered_text, '附件名应按纯文本显示')
        self.assertEqual(
            self.driver.execute_script(
                "return document.getElementById('chat-channel-name').textContent.trim();"
            ),
            payload,
            '频道名应按纯文本渲染',
        )
        self.assertEqual(self.driver.execute_script(
            "return document.querySelectorAll('#panel-chat img').length;"
        ), 0, '频道/消息区域不得因正文载荷出现 img')

        helpers = self.driver.execute_script(
            "var api = window.GroupMeshChat;"
            "if (!api) return null;"
            "return {"
            "  js: api.renderMessageBody('javascript:alert(1) data:text/html,x'),"
            "  html: api.renderMessageBody('https://example.com/a?b=1&c=2'),"
            "  badUrl: api.sanitizeUrl('javascript:alert(1)'),"
            "  dataUrl: api.sanitizeUrl('data:text/html,<script>x</script>'),"
            "  okUrl: api.sanitizeUrl('https://example.com/ok')"
            "};"
        )
        self.assertIsNotNone(helpers)
        self.assertNotIn('<a', helpers['js'])
        self.assertNotIn('javascript:', helpers['html'])
        self.assertIn('href="https://example.com/a?b=1&amp;c=2"', helpers['html'])
        self.assertEqual(helpers['badUrl'], '')
        self.assertEqual(helpers['dataUrl'], '')
        self.assertEqual(helpers['okUrl'], 'https://example.com/ok')

    def test_no_fake_online_green_dots_and_honest_member_peer_labels(self) -> None:
        sources = [*sorted((PLUGIN_DIR / 'js').glob('*.js')), PLUGIN_DIR / 'group-mesh.css']
        for path in sources:
            source = path.read_text(encoding='utf-8')
            self.assertNotIn('gm-dot-online', source, f'{path.name} 仍残留假在线绿点类名')

        sid = 'a' * 32
        data = self._base_data(sid)
        data['peers'] = [
            {
                'device_id': 'dkey_bob',
                'name': '老白PC',
                'vip': '100.88.14.3',
                'online': True,
                'shares': [],
            },
            {
                'device_id': 'dkey_cat',
                'name': '小周本',
                'vip': '100.88.14.4',
                'online': False,
                'shares': [],
            },
        ]
        self._open_with_stub(data)

        # 宽屏（1440x960 >= 780px）右侧成员栏默认展开，并可通过 members 动作收起与再展开
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var d = document.getElementById('member-drawer');"
            "return Boolean(d && !d.hidden && d.textContent.indexOf('随身本') >= 0);"
        )), '宽屏下成员抽屉未默认展开')
        self._dispatch_action('members')
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var d = document.getElementById('member-drawer');"
            "return Boolean(d && d.hidden);"
        )), '触发 members 动作未收起成员抽屉')
        self._dispatch_action('members')
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var d = document.getElementById('member-drawer');"
            "return Boolean(d && !d.hidden && d.textContent.indexOf('随身本') >= 0);"
        )), '再次触发 members 动作未重新展开成员抽屉')
        drawer_text = self.driver.execute_script(
            "return document.getElementById('member-drawer').textContent;"
        )
        self.assertIn('成员 / 已登记设备', drawer_text)
        self.assertIn('虚拟 IP', drawer_text)
        self.assertIn('不表示设备实时可达', drawer_text)
        self.assertEqual(
            self.driver.execute_script("return document.querySelectorAll('.gm-dot-online').length;"),
            0,
            '成员抽屉不得出现假在线绿点',
        )

        self._dispatch_view('files')
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var p = document.querySelector('#remote-peers-list');"
            "return Boolean(p && p.textContent.indexOf('老白PC') >= 0);"
        )), '文件共享成员列表未渲染')
        peer_text = self.driver.execute_script(
            "return document.querySelector('#remote-peers-list').textContent;"
        )
        self.assertIn('上次探测可达', peer_text)
        self.assertIn('暂不可达', peer_text)
        self.assertEqual(
            self.driver.execute_script("return document.querySelectorAll('.gm-dot-online').length;"),
            0,
            '文件共享成员列表不得出现假在线绿点',
        )

    def test_lan_opt_in_loopback_warning_subnet_share_manual_and_tutorial(self) -> None:
        sid = 'a' * 32
        data = self._base_data(sid)
        data['lanGateway']['rooms'] = [
            {
                'space_id': sid,
                'host_device': 'dkey_bob',
                'host_vip': '100.88.14.3',
                'room_id': 'room_auto_1',
                'source': 'auto',
                'forward_port': 51234,
                'motd': '老白的房间',
                'state': 'active',
                'local_proxies': [],
            }
        ]
        self._open_with_stub(data)

        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var body = document.getElementById('lan-overview-body');"
            "var sel = body && body.querySelector('[data-lan-scope]');"
            "var iface = body && body.querySelector('[data-lan-interface]');"
            "var direct = body && body.querySelector('[data-copy-text]');"
            "return Boolean(sel && sel.value === 'loopback' && iface && iface.value === '192.168.1.10'"
            "  && direct && direct.getAttribute('data-copy-text') === '100.88.14.3:51234');"
        )), '局域网卡片未以默认仅本机/网卡选项渲染')
        self.assertEqual(self.driver.execute_script(
            "var c = document.querySelector('[data-lan-share]');"
            "return Boolean(c && c.disabled);"
        ), True, '默认仅本机模式下同网段转发必须禁用')
        tutorial = self.driver.execute_script(
            "var t = document.querySelector('#lan-overview-body .gm-lan-tutorial');"
            "return {summary: t ? t.querySelector('summary').textContent : '', steps: t ? t.querySelectorAll('ol li').length : 0};"
        )
        self.assertIn('6 步指引', tutorial['summary'])
        self.assertEqual(tutorial['steps'], 6, '用户教程必须是 6 步')
        direct_btn = self.driver.execute_script(
            "var b = document.querySelector('#lan-overview-body [data-copy-text]');"
            "return b ? b.getAttribute('data-copy-text') : '';"
        )
        self.assertEqual(direct_btn, '100.88.14.3:51234',
                         '加入方必须可一键复制 host_vip:forward_port 直连地址')
        self.assertIn(
            '仅本机',
            self.driver.execute_script(
                "return document.getElementById('lan-announce-warning').textContent;"
            ),
        )

        # 切到同网段可见：确认警告弹窗 + 设置以 lan/不共享子网落盘
        self.driver.execute_script(
            "var sel = document.querySelector('[data-lan-scope]');"
            "sel.value = 'lan';"
            "sel.dispatchEvent(new Event('change', {bubbles: true}));"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var ok = document.querySelector('.modal.active [data-act=\"ok\"]');"
            "if (ok) { ok.click(); return true; }"
            "return false;"
        )), '切换到同网段可见未弹出警告确认弹窗')
        self.assertTrue(wait_until(lambda: bool(self.driver.execute_script(
            "return (window.__TEST.localLanCalls || []).some(function (c) {"
            "  return c.announce_scope === 'lan' && c.lan_share_to_subnet === false;"
            "});"
        ))), '切换到同网段可见未调用 set_local_lan_discovery')
        warning = self.driver.execute_script(
            "return document.getElementById('lan-announce-warning').textContent;"
        )
        self.assertIn('同 Wi-Fi/局域网设备将能看到房间名与端口', warning)

        # 同网段转发二次警告后开启
        self.assertTrue(wait_until(lambda: not self.driver.execute_script(
            "return document.querySelector('[data-lan-share]').disabled;"
        )), '同网段可见模式开启后转发选项应可操作')
        self.driver.execute_script(
            "var c = document.querySelector('[data-lan-share]');"
            "c.checked = true;"
            "c.dispatchEvent(new Event('change', {bubbles: true}));"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var ok = document.querySelector('.modal.active [data-act=\"ok\"]');"
            "if (ok) { ok.click(); return true; }"
            "return false;"
        )), '开启同网段转发未弹出二次警告确认弹窗')
        self.assertTrue(wait_until(lambda: bool(self.driver.execute_script(
            "return (window.__TEST.localLanCalls || []).some(function (c) {"
            "  return c.announce_scope === 'lan' && c.lan_share_to_subnet === true;"
            "});"
        ))), '开启同网段转发未调用 set_local_lan_discovery')

        # 手动发布端口退路
        self.driver.execute_script(
            "var p = document.querySelector('[data-lan-field=\"manualPort\"]');"
            "p.value = '25565';"
            "p.dispatchEvent(new Event('input', {bubbles: true}));"
            "document.querySelector('[data-lan-action=\"manual-publish\"]').click();"
        )
        self.assertTrue(wait_until(lambda: bool(self.driver.execute_script(
            "return (window.__TEST.publishCalls || []).some(function (c) {"
            "  return Number(c.game_port) === 25565;"
            "});"
        ))), '手动发布本机房间未调用 publish_manual_lan_room')
        self.assertTrue(self.driver.execute_script(
            "var diag = document.getElementById('lan-diag-body');"
            "return Boolean(diag && diag.textContent.indexOf('公告可见范围') >= 0);"
        ), '诊断面板应显示真实局域网网关状态')

    def test_composer_icon_bar_emoji_insert_and_attach_menu(self) -> None:
        sid = 'a' * 32
        data = self._base_data(sid)
        self._open_with_stub(data)
        self._dispatch_view('chat:general')
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return Boolean(document.getElementById('btn-chat-send'));"
        )))

        info = self.driver.execute_script(
            "var send = document.getElementById('btn-chat-send');"
            "var emoji = document.getElementById('btn-chat-emoji');"
            "var attach = document.getElementById('btn-chat-attach');"
            "return {"
            "  sendText: send.textContent.trim(),"
            "  sendTitle: send.getAttribute('title'),"
            "  sendAria: send.getAttribute('aria-label'),"
            "  sendHasSvg: Boolean(send.querySelector('svg use')),"
            "  emojiHasSvg: Boolean(emoji && emoji.querySelector('svg use')),"
            "  attachHasSvg: Boolean(attach && attach.querySelector('svg use'))"
            "};"
        )
        self.assertEqual(info['sendText'], '', '发送按钮不得再显示文字「发送」')
        self.assertEqual(info['sendTitle'], '发送 (Enter)')
        self.assertEqual(info['sendAria'], '发送')
        self.assertTrue(info['sendHasSvg'])
        self.assertTrue(info['emojiHasSvg'])
        self.assertTrue(info['attachHasSvg'])

        # 表情按钮打开分类式 Emoji + 表情包双 Tab 弹层，并在光标处插入 Emoji + 写入最近使用
        self.driver.execute_script(
            "try { localStorage.removeItem('gm_recent_emojis_v1'); } catch (e) {}"
            "var input = document.getElementById('chat-input');"
            "input.value = '你好世界';"
            "input.setSelectionRange(2, 2);"
            "document.getElementById('btn-chat-emoji').click();"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var p = document.getElementById('chat-emoji-popover');"
            "return Boolean(p && !p.hidden && p.querySelector('[data-chat-insert-emoji]'));"
        )), '点击表情按钮未打开插入表情弹层')
        ep_info = self.driver.execute_script(
            "var p = document.getElementById('chat-emoji-popover');"
            "var tabs = Array.from(p.querySelectorAll('.gm-ep-tab')).map(function (t) { return t.textContent.trim(); });"
            "var cats = p.querySelectorAll('.gm-ep-cat-btn').length;"
            "var emojiCount = p.querySelectorAll('[data-chat-insert-emoji]').length;"
            "return { tabs: tabs, cats: cats, emojiCount: emojiCount };"
        )
        self.assertEqual(ep_info['tabs'], ['Emoji', '表情包'], f'顶 Tab 应为 Emoji | 表情包：{ep_info}')
        self.assertEqual(ep_info['cats'], 7, '应包含 7 大表情分类')
        self.assertGreaterEqual(ep_info['emojiCount'], 200, f'常用 Emoji 应 >= 200 个：{ep_info}')

        # 切换到「表情包」Tab 验证真实表情包组轨与最右侧 + 导入按钮
        self.driver.execute_script(
            "document.querySelector('#chat-emoji-popover [data-ep-tab=\"stickers\"]').click();"
        )
        self.assertTrue(wait_until(lambda: len(self._calls('list_sticker_packs')) >= 1),
                        '切入表情包 Tab 未自动调用 list_sticker_packs')
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var p = document.getElementById('chat-emoji-popover');"
            "return Boolean(p && p.querySelector('.gm-ep-pack-rail .gm-ep-pack-add'));"
        )), '表情包 Tab 未渲染底部表情包组轨与最右侧 + 导入按钮')
        sticker_info = self.driver.execute_script(
            "var p = document.getElementById('chat-emoji-popover');"
            "return {"
            "  text: p.textContent,"
            "  hasRail: Boolean(p.querySelector('.gm-ep-pack-rail')),"
            "  hasAddBtn: Boolean(p.querySelector('.gm-ep-pack-add[data-ep-pack-import]'))"
            "};"
        )
        self.assertIn('导入', sticker_info['text'])
        self.assertTrue(sticker_info['hasRail'])
        self.assertTrue(sticker_info['hasAddBtn'])

        # 切回 Emoji Tab，点选底部「符号与物品」分类并点击表情插入
        self.driver.execute_script(
            "document.querySelector('#chat-emoji-popover [data-ep-tab=\"emoji\"]').click();"
            "document.querySelector('#chat-emoji-popover [data-ep-cat=\"symbols\"]').click();"
        )
        self.assertTrue(self.driver.execute_script(
            "return document.querySelector('#chat-emoji-popover [data-ep-cat=\"symbols\"]').classList.contains('is-active');"
        ))
        self.driver.execute_script(
            "document.querySelector('#chat-emoji-popover [data-chat-insert-emoji]').click();"
        )
        val = self.driver.execute_script("return document.getElementById('chat-input').value;")
        self.assertTrue(val.startswith('你好') and val.endswith('世界') and len(val) > 4,
                        f'Emoji 未正确插入到光标处：{val!r}')
        self.assertTrue(self.driver.execute_script(
            "var list = JSON.parse(localStorage.getItem('gm_recent_emojis_v1') || '[]');"
            "return Array.isArray(list) && list.length === 1;"
        ), '点击表情后未记入 localStorage 最近常用')
        self.assertTrue(self.driver.execute_script(
            "return document.getElementById('chat-send-btn') ? false : "
            "document.getElementById('btn-chat-send').classList.contains('has-content');"
        ))

        # 重开验证「最近使用」已包含刚才的表情；消息快捷回应默认停在 Emoji
        self.driver.execute_script("document.getElementById('btn-chat-emoji').click();")
        self.assertEqual(
            self.driver.execute_script(
                "return document.querySelectorAll('#chat-emoji-popover [data-ep-section=\"recent\"] [data-chat-insert-emoji]').length;"
            ),
            1,
            '最近使用分类未展示刚用过的表情',
        )
        self.driver.execute_script("document.getElementById('btn-chat-emoji').click();")
        self.driver.execute_script(
            "var btn = document.querySelector('[data-chat-emoji-menu]'); if (btn) btn.click();"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var p = document.getElementById('chat-emoji-popover');"
            "return Boolean(p && !p.hidden && p.querySelector('.gm-ep-tab.is-active').textContent.trim() === 'Emoji');"
        )), '消息快捷回应打开时应默认停在 Emoji Tab')
        self.driver.execute_script(
            "document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));"
        )

        # + 按钮打开轻量分类菜单（图片或视频 / 文件与压缩包）
        self.driver.execute_script("document.getElementById('btn-chat-attach').click();")
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var m = document.getElementById('chat-attach-menu');"
            "return Boolean(m && !m.hidden);"
        )), '点击 + 未打开附件分类菜单')
        menu_text = self.driver.execute_script(
            "return document.getElementById('chat-attach-menu').textContent;"
        )
        self.assertIn('图片或视频', menu_text)
        self.assertIn('文件与压缩包', menu_text)
        # Esc 关闭分类菜单
        self.driver.execute_script(
            "document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));"
        )
        self.assertTrue(self.driver.execute_script(
            "return document.getElementById('chat-attach-menu').hidden;"
        ))

    def test_pending_attachment_thumbnail_preview_and_revoke(self) -> None:
        sid = 'a' * 32
        data = self._base_data(sid)
        self._open_with_stub(data)
        self._dispatch_view('chat:general')
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return Boolean(document.getElementById('chat-file-input'));"
        )))

        self.driver.execute_script(
            "window.__REVOKED = [];"
            "var origRevoke = URL.revokeObjectURL.bind(URL);"
            "URL.revokeObjectURL = function (u) { window.__REVOKED.push(u); return origRevoke(u); };"
            "var input = document.getElementById('chat-file-input');"
            "var dt = new DataTransfer();"
            "var pngBytes = new Uint8Array([137,80,78,71,13,10,26,10,0,0,0,13,73,72,68,82]);"
            "dt.items.add(new File([pngBytes], 'demo.png', {type: 'image/png'}));"
            "dt.items.add(new File([new Uint8Array([80,75,3,4,1,2,3])], 'pack.zip', {type: 'application/zip'}));"
            "input.files = dt.files;"
            "input.dispatchEvent(new Event('change', {bubbles: true}));"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var bar = document.getElementById('chat-attachment-bar');"
            "return Boolean(bar && !bar.hidden && bar.querySelectorAll('[data-chat-remove-attachment]').length === 2);"
        )), '待发送附件预览卡片未完成渲染')

        cards = self.driver.execute_script(
            "var bar = document.getElementById('chat-attachment-bar');"
            "return {"
            "  hasImgThumb: Boolean(bar.querySelector('.gm-pending-card--image img.gm-pending-thumb[src^=\"blob:\"]')),"
            "  hasArchiveCard: Boolean(bar.querySelector('.gm-pending-card--archive')),"
            "  text: bar.textContent"
            "};"
        )
        self.assertTrue(cards['hasImgThumb'], '图片待发送卡片应渲染 blob: 缩略图')
        self.assertTrue(cards['hasArchiveCard'], '压缩包待发送卡片应使用 archive 分类样式')
        self.assertNotIn('· 待发送', cards['text'], '不应再出现旧版纯文字条「· 待发送」')

        # 移除图片卡片应调用 URL.revokeObjectURL 释放内存
        self.driver.execute_script(
            "document.querySelector('.gm-pending-card--image [data-chat-remove-attachment]').click();"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return window.__REVOKED.some(function (u) { return String(u).indexOf('blob:') === 0; });"
        )), '移除待发送图片后未调用 URL.revokeObjectURL')

    def test_tier3_attachment_cached_state_updates_after_send_refresh(self) -> None:
        sid = 'a' * 32
        data = self._base_data(sid)
        self._open_with_stub(data)
        self._dispatch_view('chat:general')
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return Boolean(document.getElementById('chat-file-input'));"
        )))

        self.driver.execute_script(
            "var input = document.getElementById('chat-file-input');"
            "var dt = new DataTransfer();"
            "dt.items.add(new File([new Uint8Array([80,75,3,4,5,6])], 'sent-pack.zip', {type: 'application/zip'}));"
            "input.files = dt.files;"
            "input.dispatchEvent(new Event('change', {bubbles: true}));"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var bar = document.getElementById('chat-attachment-bar');"
            "return Boolean(bar && bar.querySelectorAll('.gm-pending-card').length === 1);"
        )), 'Tier 3 附件未完成上传')
        self.driver.execute_script(
            "var input = document.getElementById('chat-input');"
            "input.value = '发送压缩包';"
            "input.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true}));"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var articles = Array.from(document.querySelectorAll('#chat-messages .gm-chat-msg'));"
            "var art = articles.filter(function (a) { return a.textContent.indexOf('发送压缩包') >= 0; })[0];"
            "if (!art) return false;"
            "var card = art.querySelector('.gm-chat-attachment[data-attachment-sha]');"
            "var state = card && card.querySelector('.gm-chat-att-state');"
            "return Boolean(card && state && state.getAttribute('data-state') === 'cached');"
        )), '发送刷新后 Tier 3 附件仍停留在未缓存状态')
        card_state = self.driver.execute_script(
            "var articles = Array.from(document.querySelectorAll('#chat-messages .gm-chat-msg'));"
            "var art = articles.filter(function (a) { return a.textContent.indexOf('发送压缩包') >= 0; })[0];"
            "var card = art && art.querySelector('.gm-chat-attachment[data-attachment-sha]');"
            "return {"
            "  text: card ? card.querySelector('.gm-chat-att-state').textContent.trim() : '',"
            "  save: card ? card.querySelectorAll('[data-chat-save]').length : -1,"
            "  fetch: card ? card.querySelectorAll('[data-chat-fetch]').length : -1,"
            "};"
        )
        self.assertEqual(card_state['text'], '已缓存')
        self.assertEqual(card_state['save'], 1)
        self.assertEqual(card_state['fetch'], 0)

    def test_three_tier_media_auto_fetch_lazy_thumb_manual_download_and_lightbox(self) -> None:
        sid = 'a' * 32
        tiny_png = (
            'data:image/png;base64,'
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=='
        )
        sha_t1 = '1' * 64
        sha_t1_b = '6' * 64
        sha_t2_vid = '2' * 64
        sha_t2_big = '3' * 64
        sha_t3_zip = '4' * 64
        sha_svg = '5' * 64

        data = self._base_data(sid)
        data['fetchBySha'] = {
            sha_t1: {'success': True, 'state': 'cached', 'bytes_done': 1024, 'total_bytes': 1024, 'url': tiny_png},
            sha_t1_b: {'success': True, 'state': 'cached', 'bytes_done': 2048, 'total_bytes': 2048, 'url': tiny_png},
            sha_t2_vid: {
                'success': True,
                'state': 'cached',
                'bytes_done': 50000000,
                'total_bytes': 50000000,
                'url': 'https://example.com/clip.mp4',
            },
            sha_t3_zip: {'success': True, 'state': 'cached', 'bytes_done': 2048, 'total_bytes': 2048},
        }
        data['thumbBySha'] = {
            sha_t2_vid: {'success': True, 'data_url': tiny_png},
        }
        data['messagesByKey'][f'{sid}:general'] = [
            make_message(
                'm_tiers',
                'general',
                '三级展示测试',
                attachments=[
                    {'kind': 'image', 'name': 'small.png', 'mime': 'image/png', 'size': 1024, 'sha256': sha_t1},
                    {'kind': 'image', 'name': 'second.png', 'mime': 'image/png', 'size': 2048, 'sha256': sha_t1_b},
                    {
                        'kind': 'video',
                        'name': 'raid.mp4',
                        'mime': 'video/mp4',
                        'size': 256800000,
                        'sha256': sha_t2_vid,
                        'has_thumb': True,
                        'duration_ms': 196000,
                    },
                    {
                        'kind': 'image',
                        'name': 'huge.png',
                        'mime': 'image/png',
                        'size': 15 * 1024 * 1024,
                        'sha256': sha_t2_big,
                    },
                    {'kind': 'file', 'name': 'mods.zip', 'mime': 'application/zip', 'size': 4096, 'sha256': sha_t3_zip},
                    {'kind': 'file', 'name': 'evil.svg', 'mime': 'image/svg+xml', 'size': 120, 'sha256': sha_svg},
                ],
                arrival_seq=5,
            )
        ]
        self._open_with_stub(data)
        self._dispatch_view('chat:general')

        # Tier 1 自动拉取并渲染内联图；Tier 2 视频按 has_thumb 懒加载缩略图
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return Boolean(document.querySelector('[data-attachment-sha=\"" + sha_t1 + "\"] img.gm-media-img'));"
        )), 'Tier 1 小图未自动拉取并渲染内联图')
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return Boolean(document.querySelector('[data-attachment-sha=\"" + sha_t2_vid + "\"] img.gm-media-thumb-bg'));"
        )), 'Tier 2 视频未懒加载缩略图')

        fetched = [c['args'].get('sha256') for c in self._calls('fetch_chat_attachment')]
        self.assertIn(sha_t1, fetched, 'Tier 1 小图应自动触发 fetch_chat_attachment')
        self.assertNotIn(sha_t2_vid, fetched, 'Tier 2 视频绝不得自动下载原文件')
        self.assertNotIn(sha_t2_big, fetched, 'Tier 2 大图绝不得自动下载原文件')
        self.assertNotIn(sha_t3_zip, fetched, 'Tier 3 压缩包绝不得自动下载')
        self.assertNotIn(sha_svg, fetched, 'SVG 必须落入 Tier 3 绝不得自动下载')

        # 验证 TG 风格视频卡片（时长 03:16 + 大小 + 播放按钮）与压缩包卡片（压缩包徽标）与 SVG 无 <img>
        card_check = self.driver.execute_script(
            "var vid = document.querySelector('[data-attachment-sha=\"" + sha_t2_vid + "\"]');"
            "var zip = document.querySelector('[data-attachment-sha=\"" + sha_t3_zip + "\"]');"
            "var svg = document.querySelector('[data-attachment-sha=\"" + sha_svg + "\"]');"
            "return {"
            "  vidText: vid ? vid.textContent : '',"
            "  vidHasPlay: Boolean(vid && vid.querySelector('.gm-media-center-btn')),"
            "  zipIsArchive: Boolean(zip && zip.classList.contains('gm-file-card--archive')),"
            "  zipText: zip ? zip.textContent : '',"
            "  svgTier: svg ? svg.getAttribute('data-tier') : '',"
            "  svgImgCount: svg ? svg.querySelectorAll('img').length : -1"
            "};"
        )
        self.assertIn('03:16', card_check['vidText'])
        self.assertTrue(card_check['vidHasPlay'])
        self.assertTrue(card_check['zipIsArchive'])
        self.assertIn('压缩包', card_check['zipText'])
        self.assertEqual(card_check['svgTier'], '3')
        self.assertEqual(card_check['svgImgCount'], 0, 'SVG 不得渲染为 <img>')

        # 点击 Tier 1 图片打开壳共享 createLightbox（不出现旧 #chat-lightbox）
        self.assertIsNone(
            self.driver.execute_script("return document.getElementById('chat-lightbox');"),
            'index.html 不应再包含旧版 #chat-lightbox 节点',
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return Boolean(document.querySelector('[data-attachment-sha=\"" + sha_t1_b + "\"] img.gm-media-img'));"
        )), '第二张 Tier 1 小图未自动拉取并渲染内联图')
        self.driver.execute_script(
            "document.querySelector('[data-chat-lightbox=\"" + sha_t1 + "\"]').click();"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var lb = document.querySelector('.lightbox.gm-chat-lightbox');"
            "return Boolean(lb && lb.classList.contains('active'));"
        )), '点击内联图片未打开共享 createLightbox')
        lb_state = self.driver.execute_script(
            "var lb = document.querySelector('.lightbox.gm-chat-lightbox');"
            "var img = lb.querySelector('#lightbox-img');"
            "return {"
            "  src: img.getAttribute('src') || '',"
            "  info: lb.querySelector('.lightbox-info').textContent,"
            "  counter: lb.querySelector('.lightbox-counter').textContent.trim(),"
            "  hasSave: Boolean(lb.querySelector('.gm-lightbox-save-btn[data-chat-save]'))"
            "};"
        )
        self.assertTrue(lb_state['src'].startswith('data:image/png;base64,'), f'灯箱 src 不应被误包装为 /file：{lb_state}')
        self.assertIn('small.png', lb_state['info'])
        self.assertIn('1.0 KiB', lb_state['info'])
        self.assertEqual(lb_state['counter'], '1 / 2')
        self.assertTrue(lb_state['hasSave'])

        # 滚轮缩放
        self.driver.execute_script(
            "var img = document.querySelector('.lightbox.gm-chat-lightbox #lightbox-img');"
            "img.dispatchEvent(new WheelEvent('wheel', {deltaY: -100, bubbles: true, cancelable: true}));"
        )
        transform = self.driver.execute_script(
            "return document.querySelector('.lightbox.gm-chat-lightbox #lightbox-img').style.transform;"
        )
        self.assertIn('scale(1.1)', transform, f'滚轮缩放未生效：{transform!r}')

        # 右键翻看本频道第二张已缓存图片，左键翻回
        self.driver.execute_script(
            "document.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowRight', bubbles: true}));"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var lb = document.querySelector('.lightbox.gm-chat-lightbox');"
            "return lb.querySelector('.lightbox-counter').textContent.trim() === '2 / 2'"
            "  && lb.querySelector('.lightbox-info').textContent.indexOf('second.png') >= 0;"
        )), 'ArrowRight 未翻到频道第二张图片或未更新底部 info')
        # 在灯箱内点击保存原图
        self.driver.execute_script(
            "document.querySelector('.lightbox.gm-chat-lightbox .gm-lightbox-save-btn').click();"
        )
        self.assertTrue(wait_until(lambda: any(
            c['args'].get('sha256') == sha_t1_b for c in self._calls('save_chat_attachment')
        )), '灯箱内保存原图未调用 save_chat_attachment')
        # Esc 关闭共享灯箱
        self.driver.execute_script(
            "document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var lb = document.querySelector('.lightbox.gm-chat-lightbox');"
            "return Boolean(lb && !lb.classList.contains('active'));"
        )), '按 Esc 未关闭共享灯箱')

        # 点击 Tier 2 视频卡片触发手动下载并渲染自绘磨砂玻璃播放器（无原生 controls 属性）
        self.driver.execute_script(
            "document.querySelector('[data-attachment-sha=\"" + sha_t2_vid + "\"] .gm-media-card').click();"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return Boolean(document.querySelector('[data-attachment-sha=\"" + sha_t2_vid + "\"] .gm-vplayer video'));"
        )), '点击视频卡片缓存完成后未渲染自绘视频播放器')
        vp_check = self.driver.execute_script(
            "var wrap = document.querySelector('[data-attachment-sha=\"" + sha_t2_vid + "\"] .gm-vplayer');"
            "var v = wrap.querySelector('video');"
            "return {"
            "  hasNativeControls: v.hasAttribute('controls'),"
            "  hasBar: Boolean(wrap.querySelector('.gm-vp-controls')),"
            "  hasPlay: Boolean(wrap.querySelector('.gm-vp-play-btn svg use')),"
            "  hasSeek: Boolean(wrap.querySelector('.gm-vp-seek .gm-vp-buffered')),"
            "  hasTime: Boolean(wrap.querySelector('.gm-vp-time')),"
            "  hasVol: Boolean(wrap.querySelector('.gm-vp-volume')),"
            "  hasSpeed: Boolean(wrap.querySelector('.gm-vp-speed-btn')),"
            "  hasFs: Boolean(wrap.querySelector('.gm-vp-fs-btn')),"
            "  hasSave: Boolean(wrap.querySelector('.gm-vp-save-btn[data-chat-save]')),"
            "  speeds: Array.from(wrap.querySelectorAll('[data-vp-speed]')).map(function (b) { return b.textContent.trim(); })"
            "};"
        )
        self.assertFalse(vp_check['hasNativeControls'], '自绘视频播放器不得保留原生 controls 属性')
        self.assertTrue(vp_check['hasBar'])
        self.assertTrue(vp_check['hasPlay'])
        self.assertTrue(vp_check['hasSeek'])
        self.assertTrue(vp_check['hasTime'])
        self.assertTrue(vp_check['hasVol'])
        self.assertTrue(vp_check['hasSpeed'])
        self.assertTrue(vp_check['hasFs'])
        self.assertTrue(vp_check['hasSave'])
        self.assertEqual(vp_check['speeds'], ['0.75x', '1x', '1.25x', '1.5x', '2x'])

        # 切换倍速至 1.5x
        self.driver.execute_script(
            "var wrap = document.querySelector('[data-attachment-sha=\"" + sha_t2_vid + "\"] .gm-vplayer');"
            "wrap.querySelector('.gm-vp-speed-btn').click();"
            "wrap.querySelector('[data-vp-speed=\"1.5\"]').click();"
        )
        rate_check = self.driver.execute_script(
            "var wrap = document.querySelector('[data-attachment-sha=\"" + sha_t2_vid + "\"] .gm-vplayer');"
            "return { rate: wrap.querySelector('video').playbackRate, label: wrap.querySelector('.gm-vp-speed-btn').textContent.trim() };"
        )
        self.assertEqual(rate_check['rate'], 1.5)
        self.assertEqual(rate_check['label'], '1.5x')

        # 自绘视频播放器全屏：必须对 .gm-vplayer 容器调用 requestFullscreen，不得对 <video> 调用
        fs_check = self.driver.execute_script(
            "var wrap = document.querySelector('[data-attachment-sha=\"" + sha_t2_vid + "\"] .gm-vplayer');"
            "var v = wrap.querySelector('video');"
            "var calls = { container: 0, video: 0 };"
            "wrap.requestFullscreen = function () { calls.container += 1; return Promise.resolve(); };"
            "v.requestFullscreen = function () { calls.video += 1; return Promise.resolve(); };"
            "wrap.querySelector('.gm-vp-fs-btn').click();"
            "var origFsGetter = Object.getOwnPropertyDescriptor(Document.prototype, 'fullscreenElement');"
            "Object.defineProperty(document, 'fullscreenElement', { configurable: true, get: function () { return wrap; } });"
            "document.dispatchEvent(new Event('fullscreenchange'));"
            "var entered = {"
            "  isFs: wrap.classList.contains('is-fullscreen'),"
            "  label: wrap.querySelector('.gm-vp-fs-btn').getAttribute('aria-label'),"
            "  exitVisible: getComputedStyle(wrap.querySelector('.gm-vp-ic-fs-exit')).display !== 'none',"
            "  enterHidden: getComputedStyle(wrap.querySelector('.gm-vp-ic-fs-enter')).display === 'none',"
            "  hasExitSvg: Boolean(wrap.querySelector('.gm-vp-ic-fs-exit svg'))"
            "};"
            "Object.defineProperty(document, 'fullscreenElement', { configurable: true, get: function () { return null; } });"
            "document.dispatchEvent(new Event('fullscreenchange'));"
            "var exited = {"
            "  isFs: wrap.classList.contains('is-fullscreen'),"
            "  label: wrap.querySelector('.gm-vp-fs-btn').getAttribute('aria-label')"
            "};"
            "if (origFsGetter) { Object.defineProperty(document, 'fullscreenElement', origFsGetter); }"
            "else { delete document.fullscreenElement; }"
            "return { calls: calls, entered: entered, exited: exited };"
        )
        self.assertEqual(fs_check['calls']['container'], 1, '全屏按钮必须对 .gm-vplayer 容器调用 requestFullscreen')
        self.assertEqual(fs_check['calls']['video'], 0, '全屏按钮不得回退调用 video.requestFullscreen()')
        self.assertTrue(fs_check['entered']['isFs'])
        self.assertEqual(fs_check['entered']['label'], '退出全屏')
        self.assertTrue(fs_check['entered']['exitVisible'])
        self.assertTrue(fs_check['entered']['enterHidden'])
        self.assertTrue(fs_check['entered']['hasExitSvg'])
        self.assertFalse(fs_check['exited']['isFs'])
        self.assertEqual(fs_check['exited']['label'], '全屏')

        # Tier 3 压缩包下载按钮 -> 完成后显示保存到本地
        self.driver.execute_script(
            "document.querySelector('[data-attachment-sha=\"" + sha_t3_zip + "\"] [data-chat-fetch]').click();"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var z = document.querySelector('[data-attachment-sha=\"" + sha_t3_zip + "\"]');"
            "return Boolean(z && z.querySelector('[data-chat-save]') && z.textContent.indexOf('保存到本地') >= 0);"
        )), '压缩包下载完成后未显示「保存到本地」')

    def test_upload_cancel_and_space_switch_abort_server_staging(self) -> None:
        sid = 'a' * 32
        b_sid = 'b' * 32
        data = self._base_data(sid)
        data['holdChunk'] = True
        data['statusById'][b_sid] = make_status(b_sid, '另一空间')
        data['channelsBySpace'][b_sid] = [make_channel('general', '综合')]
        data['messagesByKey'][f'{b_sid}:general'] = []
        self._open_with_stub(data)
        self._dispatch_view('chat:general')
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var n = document.getElementById('chat-channel-name');"
            "return Boolean(n && n.textContent.trim() === '综合');"
        )))

        # 空间 A 上传停在分块请求中，切换空间应立即释放 A 的服务端 staging，
        # 并把旧引用留在旧空间，不推入空间 B 的草稿。
        self.driver.execute_script(
            "var input = document.getElementById('chat-file-input');"
            "var dt = new DataTransfer();"
            "dt.items.add(new File([new Uint8Array([80,75,3,4,1,2])], 'space-a.zip', {type: 'application/zip'}));"
            "input.files = dt.files;"
            "input.dispatchEvent(new Event('change', {bubbles: true}));"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return typeof window.__resolveChunk === 'function';"
        )), '空间 A 上传未进入分块阶段')
        upload_id = self._calls('chat_append_attachment_chunk')[-1]['args']['upload_id']
        self.driver.execute_script(
            "return window.GroupMeshChat.setSpaceContext(arguments[0]);", b_sid
        )
        self.assertTrue(wait_until(lambda: any(
            c['args'].get('upload_id') == upload_id and c['args'].get('space_id') == sid
            for c in self._calls('chat_abort_attachment_upload')
        )), '切换空间未向旧空间发送 chat_abort_attachment_upload')
        self.driver.execute_script("if (window.__resolveChunk) window.__resolveChunk();")
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var s = window.GroupMeshChatInternal.state;"
            "return s.spaceId === arguments[0] && s.pendingAttachments.length === 0 && s.uploads.length === 0;",
            b_sid,
        )), '切换空间后旧上传引用污染了新空间草稿')

        # 同一空间内点取消：同样释放服务端 staging，且迟到的分块响应不能再排回传。
        self.driver.execute_script(
            "window.__TEST.holdChunk = true;"
            "var input = document.getElementById('chat-file-input');"
            "var dt = new DataTransfer();"
            "dt.items.add(new File([new Uint8Array([80,75,3,4,9,9])], 'cancel-me.zip', {type: 'application/zip'}));"
            "input.files = dt.files;"
            "input.dispatchEvent(new Event('change', {bubbles: true}));"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return typeof window.__resolveChunk === 'function' && Boolean(document.querySelector('[data-chat-cancel-upload]'));"
        )), '取消用例上传未进入可取消状态')
        upload_id_2 = self._calls('chat_append_attachment_chunk')[-1]['args']['upload_id']
        self.driver.execute_script("document.querySelector('[data-chat-cancel-upload]').click();")
        self.assertTrue(wait_until(lambda: any(
            c['args'].get('upload_id') == upload_id_2 and c['args'].get('space_id') == b_sid
            for c in self._calls('chat_abort_attachment_upload')
        )), '取消上传未释放服务端 staging')
        self.driver.execute_script("if (window.__resolveChunk) window.__resolveChunk();")
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var s = window.GroupMeshChatInternal.state;"
            "var bar = document.getElementById('chat-attachment-bar');"
            "return s.pendingAttachments.length === 0 && s.uploads.length === 0 && (!bar || bar.querySelectorAll('.gm-pending-card').length === 0);"
        )), '取消后迟到的分块响应恢复了已取消上传')

    def test_video_survives_unrelated_rerender_and_exits_fullscreen_before_removal(self) -> None:
        sid = 'a' * 32
        sha_vid = '2' * 64
        sha_zip = '4' * 64
        data = self._base_data(sid)
        data['fetchBySha'] = {
            sha_zip: {'success': True, 'state': 'cached', 'bytes_done': 64, 'total_bytes': 64},
        }
        data['messagesByKey'][f'{sid}:general'] = [
            make_message(
                'm_video_keep',
                'general',
                '播放中的视频',
                attachments=[
                    {
                        'kind': 'video',
                        'name': 'keep.mp4',
                        'mime': 'video/mp4',
                        'size': 1024,
                        'sha256': sha_vid,
                        'duration_ms': 5000,
                    },
                    {'kind': 'file', 'name': 'later.zip', 'mime': 'application/zip', 'size': 64, 'sha256': sha_zip},
                ],
                attachment_state={
                    sha_vid: {
                        'state': 'cached',
                        'bytes_done': 1024,
                        'total_bytes': 1024,
                        'url': 'https://example.com/keep.mp4',
                    },
                },
                arrival_seq=3,
            ),
        ]
        self._open_with_stub(data)
        self._dispatch_view('chat:general')
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return Boolean(document.querySelector('.gm-vplayer video'));"
        )), '已缓存视频未初始化播放器')

        kept = self.driver.execute_script(
            "window.__KEEP_PLAYER = document.querySelector('.gm-vplayer');"
            "window.__KEEP_PLAYER.__keep = 'video';"
            "window.__KEEP_PLAYER.classList.add('is-fullscreen');"
            "window.GroupMeshChat.rerenderMessages();"
            "var now = document.querySelector('.gm-vplayer');"
            "return {same: now === window.__KEEP_PLAYER, keep: now && now.__keep, fs: now && now.classList.contains('is-fullscreen')};"
        )
        self.assertTrue(kept['same'], '无关重绘销毁了正在播放/全屏的视频节点')
        self.assertEqual(kept['keep'], 'video')
        self.assertTrue(kept['fs'])

        # 同消息内另一个附件缓存完成只应局部更新该卡片，不能碰视频节点。
        self.driver.execute_script(
            "document.querySelector('[data-attachment-sha=\"" + sha_zip + "\"] [data-chat-fetch]').click();"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return Boolean(document.querySelector('[data-attachment-sha=\"" + sha_zip + "\"] [data-chat-save]'));"
        )), '同消息其他附件缓存完成后未更新为可保存状态')
        self.assertTrue(self.driver.execute_script(
            "return document.querySelector('.gm-vplayer') === window.__KEEP_PLAYER && window.__KEEP_PLAYER.__keep === 'video';"
        ), '附件局部状态更新替换了同消息内正在播放的视频')

        exited = self.driver.execute_script(
            "var wrap = window.__KEEP_PLAYER;"
            "var origExit = wrap._gmExitFs;"
            "wrap._gmExitFs = function () { window.__EXIT_CALLED = true; return origExit.apply(this, arguments); };"
            "window.GroupMeshChatInternal.state.messages = [];"
            "window.GroupMeshChat.rerenderMessages();"
            "return {called: Boolean(window.__EXIT_CALLED), stillThere: Boolean(document.querySelector('.gm-vplayer'))};"
        )
        self.assertTrue(exited['called'], '移除旧消息前未对旧播放器调用 _gmExitFs 恢复宿主全屏/导航')
        self.assertFalse(exited['stillThere'])

    def test_sticker_packs_send_import_remove_delete_and_chat_collect(self) -> None:
        sid = 'a' * 32
        tiny_png = (
            'data:image/png;base64,'
            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=='
        )
        sha_fav = '1' * 64
        sha_custom = '2' * 64
        sha_chat_sticker = '3' * 64
        sha_chat_img = '4' * 64

        data = self._base_data(sid)
        data['stickerSampleUrl'] = tiny_png
        data['pickedFolder'] = 'C:/Stickers/MyPack'
        data['stickerPacks'] = [
            {
                'pack_id': 'favorites',
                'name': '收藏',
                'is_default': True,
                'cover_sha256': '',
                'cover_url': '',
                'count': 1,
                'items': [
                    {'sha256': sha_fav, 'name': 'fav1.png', 'mime': 'image/png', 'size': 128, 'url': tiny_png}
                ],
            },
            {
                'pack_id': 'pack_cat',
                'name': '猫猫包',
                'is_default': False,
                'cover_sha256': sha_custom,
                'cover_url': tiny_png,
                'count': 1,
                'items': [
                    {'sha256': sha_custom, 'name': 'cat.png', 'mime': 'image/png', 'size': 128, 'url': tiny_png}
                ],
            },
        ]
        data['fetchBySha'] = {
            sha_chat_sticker: {'success': True, 'state': 'cached', 'bytes_done': 128, 'total_bytes': 128, 'url': tiny_png},
            sha_chat_img: {'success': True, 'state': 'cached', 'bytes_done': 128, 'total_bytes': 128, 'url': tiny_png},
        }
        data['messagesByKey'][f'{sid}:general'] = [
            make_message(
                'm_st_1',
                'general',
                '',
                attachments=[
                    {'kind': 'image', 'name': '__sticker__cat.png', 'mime': 'image/png', 'size': 128, 'sha256': sha_chat_sticker},
                    {'kind': 'image', 'name': 'photo.png', 'mime': 'image/png', 'size': 128, 'sha256': sha_chat_img},
                ],
                arrival_seq=10,
            )
        ]
        self._open_with_stub(data)
        self._dispatch_view('chat:general')

        # 聊天消息透明贴纸 148x148 无边框渲染 + 普通小图悬浮收藏按钮
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return Boolean(document.querySelector('[data-sticker=\"1\"] img.gm-media-sticker')"
            "  && document.querySelector('[data-attachment-sha=\"" + sha_chat_img + "\"] [data-chat-collect-sticker]'));"
        )), '贴纸与普通小图未正确渲染及附带收藏按钮')
        sticker_style = self.driver.execute_script(
            "var img = document.querySelector('[data-sticker=\"1\"] img.gm-media-sticker');"
            "var cs = getComputedStyle(img);"
            "return { w: cs.width, h: cs.height, bw: cs.borderTopWidth, bg: cs.backgroundColor };"
        )
        self.assertEqual(sticker_style['w'], '148px')
        self.assertEqual(sticker_style['h'], '148px')
        self.assertEqual(sticker_style['bw'], '0px')

        # 一键收藏贴纸 & 普通小图
        self.driver.execute_script(
            "document.querySelector('[data-attachment-sha=\"" + sha_chat_sticker + "\"] [data-chat-collect-sticker]').click();"
            "document.querySelector('[data-attachment-sha=\"" + sha_chat_img + "\"] [data-chat-collect-sticker]').click();"
        )
        self.assertTrue(wait_until(lambda: len(self._calls('add_sticker_from_chat')) == 2))
        collected = [c['args'].get('sha256') for c in self._calls('add_sticker_from_chat')]
        self.assertEqual(collected, [sha_chat_sticker, sha_chat_img])

        # 打开表情包 Tab，发送贴纸（并关闭面板）
        self.driver.execute_script(
            "document.getElementById('btn-chat-emoji').click();"
            "document.querySelector('#chat-emoji-popover [data-ep-tab=\"stickers\"]').click();"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return Boolean(document.querySelector('#chat-emoji-popover [data-chat-sticker=\"" + sha_fav + "\"]'));"
        )), '默认收藏包未渲染表情网格')
        self.assertIsNone(
            self.driver.execute_script("return document.querySelector('#chat-emoji-popover [data-ep-pack-delete]');"),
            '默认收藏包不得显示删除包按钮',
        )
        self.driver.execute_script(
            "document.querySelector('#chat-emoji-popover [data-chat-sticker=\"" + sha_fav + "\"]').click();"
        )
        self.assertTrue(wait_until(lambda: len(self._calls('send_sticker')) == 1))
        send_args = self._calls('send_sticker')[0]['args']
        self.assertEqual(send_args['space_id'], sid)
        self.assertEqual(send_args['channel_id'], 'general')
        self.assertEqual(send_args['sha256'], sha_fav)
        self.assertRegex(str(send_args.get('client_nonce') or ''), r'^[0-9a-f]{32}$')
        self.assertTrue(self.driver.execute_script("return document.getElementById('chat-emoji-popover').hidden;"))

        # 重开切到非默认猫猫包 -> 显示包名和删除按钮 -> 移除单张 -> 导入新包 -> 删除猫猫包
        self.driver.execute_script(
            "document.getElementById('btn-chat-emoji').click();"
            "document.querySelector('#chat-emoji-popover [data-ep-tab=\"stickers\"]').click();"
            "document.querySelector('#chat-emoji-popover [data-ep-pack-select=\"pack_cat\"]').click();"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var p = document.getElementById('chat-emoji-popover');"
            "return Boolean(p && p.textContent.indexOf('猫猫包') >= 0 && p.querySelector('[data-ep-pack-delete=\"pack_cat\"]'));"
        )), '切换非默认包后未显示包名与删除按钮')
        self.driver.execute_script(
            "document.querySelector('#chat-emoji-popover [data-sticker-remove-sha=\"" + sha_custom + "\"]').click();"
        )
        self.assertTrue(wait_until(lambda: len(self._calls('remove_sticker')) == 1))
        self.assertEqual(self._calls('remove_sticker')[0]['args'], {'pack_id': 'pack_cat', 'sha256': sha_custom})

        # 最右侧 + 导入本地文件夹
        self.driver.execute_script(
            "document.querySelector('#chat-emoji-popover .gm-ep-pack-add[data-ep-pack-import]').click();"
        )
        self.assertTrue(wait_until(lambda: len(self._calls('import_sticker_folder')) == 1))
        self.assertEqual(
            self._calls('import_sticker_folder')[0]['args'],
            {'folder_path': 'C:/Stickers/MyPack', 'name': 'MyPack'},
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var p = document.getElementById('chat-emoji-popover');"
            "return Boolean(p && p.textContent.indexOf('MyPack') >= 0);"
        )), '导入完成后未自动切换到新表情包')

        # 删除猫猫包
        self.driver.execute_script(
            "document.querySelector('#chat-emoji-popover [data-ep-pack-select=\"pack_cat\"]').click();"
            "document.querySelector('#chat-emoji-popover [data-ep-pack-delete=\"pack_cat\"]').click();"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var ok = document.querySelector('.modal.active [data-act=\"ok\"]');"
            "if (ok) { ok.click(); return true; }"
            "return false;"
        )), '删除表情包组未弹出确认框')
        self.assertTrue(wait_until(lambda: len(self._calls('delete_sticker_pack')) == 1))
        self.assertEqual(self._calls('delete_sticker_pack')[0]['args'], {'pack_id': 'pack_cat'})

    def test_text_attachment_preview_whitelist_xss_truncation_gbk_and_errors(self) -> None:
        sid = 'a' * 32
        sha_txt = '1' * 64
        sha_md = '2' * 64
        sha_big = '3' * 64
        sha_gbk = '4' * 64
        sha_404 = '5' * 64
        sha_remote = '6' * 64
        sha_html = '7' * 64
        sha_htm = '8' * 64
        sha_xhtml = '9' * 64
        sha_svg = 'a' * 64

        data = self._base_data(sid)

        def cached_url(s: str) -> str:
            return f'/api/group-mesh/chat-blob/{sid}/{s}'
        data['messagesByKey'][f'{sid}:general'] = [
            make_message(
                'm_text_preview',
                'general',
                '纯文本预览测试',
                attachments=[
                    {'kind': 'file', 'name': 'note.TXT', 'mime': 'text/plain', 'size': 128, 'sha256': sha_txt},
                    {'kind': 'file', 'name': 'readme.md', 'mime': 'text/markdown', 'size': 64, 'sha256': sha_md},
                    {'kind': 'file', 'name': 'huge.log', 'mime': 'text/plain', 'size': 600 * 1024, 'sha256': sha_big},
                    {'kind': 'file', 'name': 'legacy.txt', 'mime': 'text/plain', 'size': 12, 'sha256': sha_gbk},
                    {'kind': 'file', 'name': 'evicted.json', 'mime': 'application/json', 'size': 32, 'sha256': sha_404},
                    {'kind': 'file', 'name': 'remote.yaml', 'mime': 'text/yaml', 'size': 32, 'sha256': sha_remote},
                    {'kind': 'file', 'name': 'page.html', 'mime': 'text/plain', 'size': 48, 'sha256': sha_html},
                    {'kind': 'file', 'name': 'old.htm', 'mime': 'text/html', 'size': 48, 'sha256': sha_htm},
                    {'kind': 'file', 'name': 'strict.xhtml', 'mime': 'application/xhtml+xml', 'size': 48, 'sha256': sha_xhtml},
                    {'kind': 'file', 'name': 'icon.svg', 'mime': 'image/svg+xml', 'size': 48, 'sha256': sha_svg},
                ],
                arrival_seq=20,
            )
        ]
        att_states = data['messagesByKey'][f'{sid}:general'][0]['local']['attachment_states'] = {}
        for s in (sha_txt, sha_md, sha_big, sha_gbk, sha_404, sha_html, sha_htm, sha_xhtml, sha_svg):
            att_states[s] = {'state': 'cached', 'bytes_done': 48, 'total_bytes': 48, 'url': cached_url(s)}

        self._open_with_stub(data)
        self._dispatch_view('chat:general')
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return Boolean(document.querySelector('[data-attachment-sha=\"" + sha_txt + "\"]'));"
        )), '纯文本附件卡片未渲染')

        # 注入受控 window.fetch 模拟 /api/group-mesh/chat-blob/ 响应
        self.driver.execute_script(
            "window.__XSS = 0;"
            "window.__ORIG_FETCH = window.fetch;"
            "var xssText = '第一行\\n<img src=x onerror=\"window.__XSS=1\">\\n<script>window.__XSS=2</script>\\n';"
            "var bigBytes = new Uint8Array(600 * 1024);"
            "bigBytes.fill(65);"
            "var gbkBytes = new Uint8Array([0xC4, 0xE3, 0xBA, 0xC3, 0x0A, 0xB2, 0xE2, 0xCA, 0xD4]);"
            "var makeRes = function (bytes, status) {"
            "  var buf = bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength);"
            "  return Promise.resolve({"
            "    ok: status >= 200 && status < 300,"
            "    status: status,"
            "    arrayBuffer: function () { return Promise.resolve(buf); }"
            "  });"
            "};"
            "window.fetch = function (url) {"
            "  var u = String(url || '');"
            "  if (u.indexOf('" + sha_txt + "') >= 0) return makeRes(new TextEncoder().encode(xssText), 200);"
            "  if (u.indexOf('" + sha_md + "') >= 0) return makeRes(new TextEncoder().encode('# 标题\\n内容'), 200);"
            "  if (u.indexOf('" + sha_big + "') >= 0) return makeRes(bigBytes, 200);"
            "  if (u.indexOf('" + sha_gbk + "') >= 0) return makeRes(gbkBytes, 200);"
            "  if (u.indexOf('" + sha_404 + "') >= 0) return makeRes(new Uint8Array(0), 404);"
            "  return makeRes(new Uint8Array(0), 404);"
            "};"
        )

        # 白名单与按钮顺序核验
        check = self.driver.execute_script(
            "var card = function (sha) { return document.querySelector('[data-attachment-sha=\"' + sha + '\"]'); };"
            "var btnOrder = function (sha) {"
            "  return Array.from(card(sha).querySelectorAll('.gm-file-card-actions button')).map(function (b) {"
            "    return b.getAttribute('data-chat-text-preview') ? 'preview' : (b.getAttribute('data-chat-save') ? 'save' : 'other');"
            "  });"
            "};"
            "return {"
            "  txt: btnOrder('" + sha_txt + "'),"
            "  md: btnOrder('" + sha_md + "'),"
            "  remoteHasPreview: Boolean(card('" + sha_remote + "').querySelector('[data-chat-text-preview]')),"
            "  htmlHasPreview: Boolean(card('" + sha_html + "').querySelector('[data-chat-text-preview]')),"
            "  htmHasPreview: Boolean(card('" + sha_htm + "').querySelector('[data-chat-text-preview]')),"
            "  xhtmlHasPreview: Boolean(card('" + sha_xhtml + "').querySelector('[data-chat-text-preview]')),"
            "  svgHasPreview: Boolean(card('" + sha_svg + "').querySelector('[data-chat-text-preview]'))"
            "};"
        )
        self.assertEqual(check['txt'], ['preview', 'save'], '.TXT 应在「保存到本地」左侧显示「预览」')
        self.assertEqual(check['md'], ['preview', 'save'], '.md 应在「保存到本地」左侧显示「预览」')
        self.assertFalse(check['remoteHasPreview'], '未缓存的 .yaml 不得显示「预览」')
        self.assertFalse(check['htmlHasPreview'], '.html 绝不得显示「预览」')
        self.assertFalse(check['htmHasPreview'], '.htm 绝不得显示「预览」')
        self.assertFalse(check['xhtmlHasPreview'], '.xhtml 绝不得显示「预览」')
        self.assertFalse(check['svgHasPreview'], '.svg 绝不得显示「预览」')
        self.assertNotIn(
            sha_remote,
            [c['args'].get('sha256') for c in self._calls('fetch_chat_attachment')],
            'Tier 3 纯文本附件绝不得自动下载',
        )

        # 点击 .TXT 预览：验证弹窗开启、modalOpen 同步、纯文本防 XSS 与行数统计
        self.driver.execute_script(
            "document.querySelector('[data-chat-text-preview=\"" + sha_txt + "\"]').click();"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var m = document.getElementById('chat-text-preview-modal');"
            "var pre = document.getElementById('chat-text-preview-content');"
            "return Boolean(m && m.classList.contains('active') && pre && !pre.hidden && pre.textContent.length > 0);"
        )), '点击「预览」未打开弹窗或未填充内容')
        txt_modal = self.driver.execute_script(
            "var pre = document.getElementById('chat-text-preview-content');"
            "return {"
            "  title: document.getElementById('chat-text-preview-title').textContent,"
            "  meta: document.getElementById('chat-text-preview-meta').textContent,"
            "  text: pre.textContent,"
            "  childEls: pre.querySelectorAll('*').length,"
            "  xss: window.__XSS,"
            "  modalOpenPost: (window.__CHROME_POSTS || []).some(function (p) { return p.modalOpen === true; })"
            "};"
        )
        self.assertEqual(txt_modal['title'], 'note.TXT')
        self.assertIn('3 行', txt_modal['meta'])
        self.assertIn('<img src=x onerror="window.__XSS=1">', txt_modal['text'])
        self.assertIn('<script>window.__XSS=2</script>', txt_modal['text'])
        self.assertEqual(txt_modal['childEls'], 0, '预览 <pre> 内不得解析出任何 HTML 子元素')
        self.assertEqual(txt_modal['xss'], 0, '包含危险标签的纯文本绝不得触发 XSS')
        self.assertTrue(txt_modal['modalOpenPost'], '打开预览弹窗应同步 modalOpen=true 到壳')

        # Esc 关闭弹窗并同步 modalOpen=false
        self.driver.execute_script(
            "document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var m = document.getElementById('chat-text-preview-modal');"
            "return Boolean(m && !m.classList.contains('active'));"
        )), '按 Esc 未关闭纯文本预览弹窗')
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var posts = window.__CHROME_POSTS || [];"
            "return posts.length > 0 && posts[posts.length - 1].modalOpen === false;"
        )), '关闭预览弹窗后未同步 modalOpen=false 到壳')

        # 超 512 KiB 截断提示
        self.driver.execute_script(
            "document.querySelector('[data-chat-text-preview=\"" + sha_big + "\"]').click();"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var n = document.getElementById('chat-text-preview-notice');"
            "var pre = document.getElementById('chat-text-preview-content');"
            "return Boolean(n && !n.hidden && pre && !pre.hidden && pre.textContent.length === 512 * 1024);"
        )), '超大文件未按 512 KiB 截断或未显示截断提示')
        notice_text = self.driver.execute_script(
            "return document.getElementById('chat-text-preview-notice').textContent;"
        )
        self.assertEqual(
            notice_text,
            '文件较大，当前仅预览前 512 KiB，可点击「保存到本地」查看完整内容',
        )
        self.driver.execute_script(
            "document.querySelector('#chat-text-preview-modal .gm-modal-close').click();"
        )
        self.assertTrue(wait_until(lambda: not self.driver.execute_script(
            "return document.getElementById('chat-text-preview-modal').classList.contains('active');"
        )))

        # GBK/GB18030 中文文件自动识别解码（参考 document-reader 的解码顺序）
        self.driver.execute_script(
            "document.querySelector('[data-chat-text-preview=\"" + sha_gbk + "\"]').click();"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var pre = document.getElementById('chat-text-preview-content');"
            "return Boolean(pre && !pre.hidden && pre.textContent.indexOf('你好') >= 0);"
        )), 'GBK/GB18030 纯文本未正确解码')
        gbk_meta = self.driver.execute_script(
            "return document.getElementById('chat-text-preview-meta').textContent;"
        )
        self.assertIn('GB18030', gbk_meta)
        self.driver.execute_script(
            "document.querySelector('#chat-text-preview-modal .gm-modal-close').click();"
        )
        self.assertTrue(wait_until(lambda: not self.driver.execute_script(
            "return document.getElementById('chat-text-preview-modal').classList.contains('active');"
        )))

        # 缓存淘汰 / 404 错误提示
        self.driver.execute_script(
            "document.querySelector('[data-chat-text-preview=\"" + sha_404 + "\"]').click();"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var st = document.getElementById('chat-text-preview-state');"
            "return Boolean(st && !st.hidden && st.classList.contains('is-error'));"
        )), '缓存淘汰（404）时未显示错误提示')
        err_info = self.driver.execute_script(
            "return {"
            "  text: document.getElementById('chat-text-preview-state').textContent,"
            "  copyDisabled: document.getElementById('btn-text-preview-copy').disabled"
            "};"
        )
        self.assertIn('缓存中未找到该文件', err_info['text'])
        self.assertTrue(err_info['copyDisabled'])

    def test_avatar_circle_crop_and_profile_banner_image(self) -> None:
        from selenium.webdriver.common.action_chains import ActionChains
        from selenium.webdriver.common.by import By
        from selenium.webdriver.common.keys import Keys

        sid = 'a' * 32
        data = self._base_data(sid)
        data['statusById'][sid]['profiles'] = {}
        self._open_with_stub(data)
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return Boolean(window.GroupMeshApp);"
        )))

        tmp = Path(tempfile.mkdtemp(prefix='cubby-gm-crop-'))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        source = tmp / 'two-tone.png'
        source.write_bytes(make_two_tone_png(400, 200))

        self.driver.execute_script("window.GroupMeshApp.openProfileEditModal();")
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return document.getElementById('profile-modal').classList.contains('active');"
        )))

        def upload_file(selector: str, path: Path) -> None:
            element = self.driver.find_element(By.CSS_SELECTOR, selector)
            self.driver.execute_script(
                "arguments[0].removeAttribute('hidden');"
                "arguments[0].style.display='block';"
                "arguments[0].style.position='fixed';"
                "arguments[0].style.left='-9999px';"
                "arguments[0].style.top='0';",
                element,
            )
            element.send_keys(str(path))

        upload_file('#profile-avatar-file', source)
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var c = window.GroupMeshApp.state.profileCrop;"
            "return Boolean(c && c.kind === 'avatar' && c.naturalWidth === 400 && c.naturalHeight === 200);"
        )), '选择头像图片后没有进入圆形裁剪编辑器')
        self.assertTrue(self.driver.execute_script(
            "var row = document.getElementById('profile-edit-avatar-row');"
            "var cropper = document.getElementById('profile-image-cropper');"
            "var mask = document.getElementById('profile-image-crop-mask');"
            "return row.hidden && !cropper.hidden && !mask.hidden &&"
            "  document.getElementById('profile-image-crop-stage').classList.contains('is-avatar');"
        ), '头像裁剪器初始显示状态不正确')
        initial = self.driver.execute_script(
            "var c = window.GroupMeshApp.state.profileCrop;"
            "return { zoom: c.zoom, offsetX: c.offsetX, offsetY: c.offsetY,"
            "  stageW: c.stageW, stageH: c.stageH };"
        )
        self.assertEqual(initial['zoom'], 1)
        self.assertGreater(initial['stageW'], 0)

        stage = self.driver.find_element(By.ID, 'profile-image-crop-stage')
        ActionChains(self.driver).move_to_element(stage).click_and_hold().move_by_offset(
            36, 10
        ).release().perform()
        moved = self.driver.execute_script(
            "var c = window.GroupMeshApp.state.profileCrop;"
            "return { offsetX: c.offsetX, offsetY: c.offsetY };"
        )
        self.assertGreater(moved['offsetX'], 10, '拖动头像图片没有移动取景位置')

        self.driver.execute_script(
            "var el = document.getElementById('profile-image-crop-zoom');"
            "el.value = '2';"
            "el.dispatchEvent(new Event('input', { bubbles: true }));"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return Math.abs(window.GroupMeshApp.state.profileCrop.zoom - 2) < 0.001;"
        )), '缩放滑杆没有改变头像缩放')
        self.driver.execute_script(
            "document.getElementById('profile-image-crop-stage').focus();"
        )
        before_key = self.driver.execute_script(
            "return window.GroupMeshApp.state.profileCrop.offsetX;"
        )
        self.driver.switch_to.active_element.send_keys(Keys.ARROW_LEFT)
        keyboard = self.driver.execute_script(
            "var c = window.GroupMeshApp.state.profileCrop; return { x: c.offsetX, zoom: c.zoom };"
        )
        self.assertEqual(keyboard['zoom'], 2)
        self.assertLess(keyboard['x'], before_key, '方向键没有微调头像取景位置')

        self.driver.execute_script("document.getElementById('btn-profile-crop-apply').click();")
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var s = window.GroupMeshApp.state;"
            "return Boolean(s.profileDraftAvatarB64) && !s.profileCrop;"
        )), '应用头像裁剪没有生成头像草稿')
        avatar_state = self.driver.execute_script(
            "return { mime: window.GroupMeshApp.state.profileDraftAvatarMime,"
            "  src: document.querySelector('#profile-edit-avatar-preview img') ?"
            "    document.querySelector('#profile-edit-avatar-preview img').getAttribute('src') : '' };"
        )
        self.assertIn(avatar_state['mime'], ('image/webp', 'image/jpeg'))
        self.assertTrue(avatar_state['src'].startswith('data:image/'))

        upload_file('#profile-banner-file', source)
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var c = window.GroupMeshApp.state.profileCrop;"
            "return Boolean(c && c.kind === 'banner' && c.naturalWidth === 400);"
        )), '选择横幅图片后没有进入横幅裁剪编辑器')
        self.assertTrue(self.driver.execute_script(
            "var row = document.getElementById('profile-edit-banner-row');"
            "var cropper = document.getElementById('profile-image-cropper');"
            "return row.hidden && !cropper.hidden &&"
            "  document.getElementById('profile-image-crop-stage').classList.contains('is-banner');"
        ), '横幅裁剪器初始显示状态不正确')
        banner_stage_info = self.driver.execute_script(
            "var c = window.GroupMeshApp.state.profileCrop;"
            "return { w: c.stageW, h: c.stageH };"
        )
        self.assertAlmostEqual(
            banner_stage_info['w'] / banner_stage_info['h'], 16 / 5, places=1,
            msg='横幅裁剪框不是 16:5',
        )
        ActionChains(self.driver).move_to_element(stage).click_and_hold().move_by_offset(
            0, 20
        ).release().perform()
        banner_moved = self.driver.execute_script(
            "var c = window.GroupMeshApp.state.profileCrop;"
            "return { offsetY: c.offsetY };"
        )
        self.assertGreater(banner_moved['offsetY'], 5, '拖动横幅图片没有改变垂直取景')

        self.driver.execute_script(
            "var el = document.getElementById('profile-image-crop-zoom');"
            "el.value = '1.5';"
            "el.dispatchEvent(new Event('input', { bubbles: true }));"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return Math.abs(window.GroupMeshApp.state.profileCrop.zoom - 1.5) < 0.001;"
        )), '缩放滑杆没有改变横幅缩放')
        self.driver.execute_script("document.getElementById('btn-profile-crop-apply').click();")
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var s = window.GroupMeshApp.state;"
            "return Boolean(s.profileDraftBannerB64) && !s.profileCrop;"
        )), '应用横幅裁剪没有生成横幅草稿')
        self.assertTrue(self.driver.execute_script(
            "var img = document.getElementById('profile-banner-preview-img');"
            "return Boolean(img && !img.hidden && (img.getAttribute('src') || '').indexOf('data:image/') === 0);"
        ), '应用横幅后没有显示横幅预览')

        self.driver.execute_script("document.getElementById('btn-save-profile').click();")
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return Boolean(window.__TEST.profileUpdates && window.__TEST.profileUpdates.length);"
        )), '保存资料没有调用 update_profile')
        update = self.driver.execute_script("return window.__TEST.profileUpdates[0];")
        self.assertTrue(update.get('avatar_b64'), '保存资料缺少裁剪后的头像')
        self.assertIn(update.get('avatar_mime'), ('image/webp', 'image/jpeg'))
        self.assertTrue(update.get('banner_b64'), '保存资料缺少裁剪后的横幅')
        self.assertIn(update.get('banner_mime'), ('image/webp', 'image/jpeg'))

        sizes = self.driver.execute_async_script(
            "var done = arguments[arguments.length - 1];"
            "var s = window.GroupMeshApp.state;"
            "var pending = 2; var out = {};"
            "function one(key, b64, mime) {"
            "  var img = new Image();"
            "  img.onload = function () { out[key] = [img.naturalWidth, img.naturalHeight];"
            "    pending -= 1; if (!pending) done(out); };"
            "  img.onerror = function () { out[key] = [0, 0];"
            "    pending -= 1; if (!pending) done(out); };"
            "  img.src = 'data:' + mime + ';base64,' + b64;"
            "}"
            "one('avatar', s.profileDraftAvatarB64, s.profileDraftAvatarMime);"
            "one('banner', s.profileDraftBannerB64, s.profileDraftBannerMime);"
        )
        self.assertEqual(sizes['avatar'], [128, 128])
        self.assertEqual(sizes['banner'], [960, 300])

        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return !document.getElementById('profile-modal').classList.contains('active');"
        )), '保存后个人资料弹窗未关闭')
        banner_popover = self.driver.execute_script(
            "var App = window.GroupMeshApp;"
            "var st = App.state.status;"
            "st.profiles = st.profiles || {};"
            "st.profiles['acct_owner'] = {"
            "  display_name: '阿泽', bio: '', avatar_sha256: '',"
            "  banner_sha256: 'c'.repeat(64), updated_at: 1"
            "};"
            "App.state.profiles = st.profiles;"
            "App.renderProfilePopover('acct_owner');"
            "var img = document.querySelector('#profile-popover .gm-profile-banner-img');"
            "return img ? { present: true, src: img.getAttribute('src') || '' } : { present: false };"
        )
        self.assertTrue(banner_popover['present'], f'身份卡片没有渲染横幅图片：{banner_popover}')
        self.assertTrue(banner_popover['src'].startswith('data:image/'))

    def test_overview_hides_install_button_and_connect_requests_tun(self) -> None:
        sid = 'a' * 32
        data = self._base_data(sid)
        status = data['statusById'][sid]
        status['tun'] = {
            'daemon': {'available': False, 'running': False, 'interface_name': 'cubby0'},
            'service': {
                'supported': True,
                'installed': False,
                'running': False,
                'status_text': 'Windows 服务未安装',
            },
            'local': {'tun_role': 'dynamic', 'active_spaces': 0},
        }
        status['space']['tun_desired'] = False
        status['space']['tun_effective'] = False
        self._open_with_stub(data)
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "var strip = document.getElementById('overview-tun-strip');"
            "return Boolean(strip && strip.querySelector('[data-toggle-space-tun]'));"
        )), '概览页没有渲染虚拟局域网连接按钮')
        controls = self.driver.execute_script(
            "return {"
            "  mainInstall: document.querySelectorAll('#overview-tun-strip [data-install-tun]').length,"
            "  toggle: document.querySelectorAll('#overview-tun-strip [data-toggle-space-tun]').length,"
            "  diagInstall: document.querySelectorAll('#tun-diag-actions [data-install-tun]').length"
            "};"
        )
        self.assertEqual(controls['mainInstall'], 0, '主页面仍显示安装虚拟网卡服务按钮')
        self.assertEqual(controls['toggle'], 1)
        self.assertEqual(controls['diagInstall'], 1, '诊断面板应保留手动安装服务入口')
        self.driver.execute_script(
            "document.querySelector('#overview-tun-strip [data-toggle-space-tun]').click();"
        )
        self.assertTrue(wait_until(lambda: self.driver.execute_script(
            "return (window.__CALLS || []).some(function (c) { return c.method === 'set_space_tun'; });"
        )), '点击连接虚拟局域网没有调用 set_space_tun')
        call = self.driver.execute_script(
            "return (window.__CALLS || []).filter(function (c) { return c.method === 'set_space_tun'; }).pop();"
        )
        self.assertEqual(call['args'].get('space_id'), sid)
        self.assertIs(call['args'].get('enabled'), True)


if __name__ == '__main__':   # pragma: no cover
    unittest.main()
