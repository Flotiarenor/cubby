"""团体名单（roster）：身份与授权的边界。

本模块是团体名单的可执行实现，验证规则 1–6 逐条对应 `Roster.accepts()`。

## 两个权威面

名单只回答"谁的名单里有谁、谁是群主/管理员"。**群主与管理员对成员设备上的数据
没有任何特权** —— 数据访问由各设备属主自己签发的共享项 ACL 决定（见 shares.py）。
本模块不提供任何"管理员可访问他人文件"的路径。

## 版本链与收敛

名单是**链式**的：`version` 单调递增，`prev` 指向前一份名单的哈希。
规则 2 保证一份名单只有一个直接后继，于是并发签发（两名管理员同时改名单）
产生的两份候选必然 `version` 与 `prev` 都相同 —— 此时按**名单哈希字典序取较小者**
收敛，各节点无需通信即可得到同一结果。被丢弃的一份需要重新签发。

## 宽限策略

**软件不做版本强制**：`expires` 只是提示字段，到期不阻断通信；节点也不因对方
名单较旧而拒绝连接（见 `staleness_report()`）。需要写明后果：移除成员的有效
窗口没有上界 —— 被移除者与尚未更新的节点之间仍可通信，直到后者更新。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Protocol, Tuple

from . import crypto_prims as cp
from .records import (
    RecordError,
    SignedRecord,
    b64_field,
    b64_list_field,
    encode_fields,
    int_field,
    pretty,
    str_field,
)

# 名单里的角色。owner 唯一，admin 可以多名，member 是其余主体。
ROLE_OWNER = 'owner'
ROLE_ADMIN = 'admin'
ROLE_MEMBER = 'member'

# 默认有效期：180 天。它只是提示，不阻断通信。
DEFAULT_TTL_SECONDS = 180 * 24 * 3600


def _str_map_field(data: Dict[str, Any], field_name: str) -> Dict[str, str]:
    if field_name not in data:
        return {}
    raw = data.get(field_name)
    if not isinstance(raw, dict):
        raise RecordError(f'字段 {field_name} 必须是字符串到字符串的映射')
    result: Dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise RecordError(f'字段 {field_name} 的键和值都必须是字符串')
        result[key] = value
    return result


@dataclass
class RosterEntry:
    """名单里的一个成员：主体 + 该主体已授权的设备公钥集合。"""

    name: str
    principal_key: bytes
    device_keys: List[bytes] = field(default_factory=list)
    # 设备 Ed25519 公钥 base64 -> 虚拟 IPv4 / WireGuard X25519 公钥 base64。
    # 两个字段均为可选：旧版名单不含它们时按空映射处理，且序列化时省略以保持
    # 规范化签名哈希字节不变。
    device_vips: Dict[str, str] = field(default_factory=dict)
    device_wg_keys: Dict[str, str] = field(default_factory=dict)

    @property
    def id(self) -> str:
        return self.principal_key[:8].hex()

    def to_dict(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {'name': self.name, 'pubkey': cp.b64(self.principal_key),
                                'devices': [cp.b64(d) for d in self.device_keys]}
        if self.device_vips:
            data['device_vips'] = dict(self.device_vips)
        if self.device_wg_keys:
            data['device_wg_keys'] = dict(self.device_wg_keys)
        return data

    @staticmethod
    def from_dict(data: Dict[str, Any]) -> 'RosterEntry':
        return RosterEntry(name=str_field(data, 'name'),
                           principal_key=b64_field(data, 'pubkey', 32),
                           device_keys=b64_list_field(data, 'devices', expect_len=32),
                           device_vips=_str_map_field(data, 'device_vips'),
                           device_wg_keys=_str_map_field(data, 'device_wg_keys'))


@dataclass
class Roster(SignedRecord):
    """一份团体名单。

    `signature` 只有在 `sign()` 之后才有值；从线上收到的名单一律先 `verify()` 再
    `accepts()`，顺序不能反 —— 未验签的字段不可信，用它们做决策等于把授权交给
    任何能发包的人。
    """

    group: str
    version: int
    prev: Optional[bytes]
    expires: int
    owner_key: bytes
    admin_keys: List[bytes]
    members: List[RosterEntry]
    signature: bytes = b''

    FIELDS = ('group', 'version', 'prev', 'expires', 'owner', 'admins', 'members')

    # ── 序列化 ────────────────────────────────────────────────────────────

    def _to_fields(self) -> Dict[str, Any]:
        return {
            'group': self.group,
            'version': self.version,
            'prev': cp.b64(self.prev) if self.prev else None,
            'expires': self.expires,
            'owner': cp.b64(self.owner_key),
            'admins': [cp.b64(k) for k in self.admin_keys],
            'members': [m.to_dict() for m in self.members],
        }

    def to_dict(self) -> Dict[str, Any]:
        data = self._to_fields()
        data['sig'] = cp.b64(self.signature)
        return data

    @staticmethod
    def from_dict(data: Dict[str, Any]) -> 'Roster':
        prev_raw = data.get('prev')
        if prev_raw is not None and not isinstance(prev_raw, str):
            raise RecordError('字段 prev 必须是 base64 字符串或 null')
        members_raw = data.get('members')
        if not isinstance(members_raw, list):
            raise RecordError('字段 members 必须是数组')
        roster = Roster(
            group=str_field(data, 'group'),
            version=int_field(data, 'version', minimum=0),
            prev=cp.b64d(prev_raw) if prev_raw else None,
            expires=int_field(data, 'expires', minimum=0),
            owner_key=b64_field(data, 'owner', 32),
            admin_keys=b64_list_field(data, 'admins', expect_len=32),
            members=[RosterEntry.from_dict(m) for m in members_raw],
            signature=b64_field(data, 'sig', 64),
        )
        roster.validate_structure()
        return roster

    def validate_structure(self) -> None:
        """结构性检查：与"相对某份旧名单"无关的约束都在这里。"""
        if not self.members:
            raise RecordError('名单至少要有一名成员')
        principals = [m.principal_key for m in self.members]
        if len(set(principals)) != len(principals):
            raise RecordError('同一主体在名单里出现多次')
        devices = [d for m in self.members for d in m.device_keys]
        if len(set(devices)) != len(devices):
            raise RecordError('同一设备公钥出现在多个成员名下')
        if self.owner_key not in principals:
            raise RecordError('群主主体不在成员列表里')
        for admin in self.admin_keys:
            if admin not in principals:
                raise RecordError(f'管理员 {admin[:8].hex()} 不在成员列表里')
        if len(set(self.admin_keys)) != len(self.admin_keys):
            raise RecordError('管理员列表含重复项')
        if self.owner_key in self.admin_keys:
            raise RecordError('群主不应同时出现在管理员列表里（群主权限已更高）')

    # ── 身份查询 ──────────────────────────────────────────────────────────

    @property
    def content_hash(self) -> bytes:
        """名单内容的规范化哈希，即后继名单 `prev` 字段的取值。

        只对**参与签名的字段**求值（不含 `sig` 本身）：同一份名单内容无论由谁
        重签，`prev` 链的指向都一致，规则 2 的"直接后继"判定因此稳定。
        """
        return cp.blake2s(encode_fields(self._to_fields()))

    def entry_of(self, principal_key: bytes) -> Optional[RosterEntry]:
        for member in self.members:
            if member.principal_key == principal_key:
                return member
        return None

    def entry_of_device(self, device_key: bytes) -> Optional[RosterEntry]:
        """按**设备**公钥反查成员。

        规则是"资源属主按主体判定，不按设备判定"，因此授权最终一定
        落到 `entry_of()` 的结果上；本方法只用于握手阶段"这台设备属于哪个主体"。
        """
        for member in self.members:
            if device_key in member.device_keys:
                return member
        return None

    def role_of(self, principal_key: bytes) -> Optional[str]:
        if principal_key == self.owner_key:
            return ROLE_OWNER
        if principal_key in self.admin_keys:
            return ROLE_ADMIN
        if self.entry_of(principal_key) is not None:
            return ROLE_MEMBER
        return None

    def contains_principal(self, principal_key: bytes) -> bool:
        return self.entry_of(principal_key) is not None

    def contains_device(self, device_key: bytes) -> bool:
        return self.entry_of_device(device_key) is not None

    def is_expired(self, now: Optional[int] = None) -> bool:
        now = int(time.time()) if now is None else now
        return now > self.expires

    # ── 祖先判定（名单分发的准入条件）───────────────────────────────────────

    def appears_in_chain(self, other: 'Roster', *,
                         history: Optional[List['Roster']] = None,
                         our_history: Optional[List['Roster']] = None,
                         max_depth: int = 64) -> bool:
        """本名单是否出现在 `other` 一侧的名单链里（链 = `history` + `other`）。

        这是"**对端拿得出本机这份名单（或它的后代）**"的判定，也是自动分发的
        准入条件：能证明自己见过这个团体、且不比本机旧，才能换到本团体的名单。

        ## 为什么不是 `is_ancestor_of(other)`

        名字换掉是因为语义不同，而且原写法有个**真实的判定陷阱**：
        "A 是 B 的祖先"在常规用法里含"就是 B"（A 出现在 B 自己的链上），
        于是"在链里找 A"，而那个链**本来就含有 A** 时，判定总为真。
        实测踩到：把待查的目标也放进 history，结论永远是"找到了" ——
        一个无关团体的名单因此通过了准入。本方法只对调用方给出的链逐项比对
        `self` 的 `(group, version, content_hash)`，不把 `self` 掺进待查链，
        因此不存在这个自指问题。

        ## 两个方向（比较的是不同的对象，容易写反）

        `A.appears_in_chain(B, history=B 的链)`：在 **B 一侧**的链里找 **A** ——
        用来回答"对端给的这份（或它的祖先）我们认不认"。

        `A.appears_in_chain(B, our_history=A 一侧的链)`：在 **A 一侧**的链里找 **B**
        —— 用来回答"对端手里那份是不是本机认得的某一份"。
        **这一路的比较对象是 `other`，不是 `self`**：写成比 `self` 会让任何调用都
        返回真（`self` 与 `self` 当然相等），实测就是这么错的 —— 表现是一个无关
        团体的名单被判定为"本机认得"。

        只比对 `(group, version, content_hash)` 不动签名：血缘本身不构成授权，
        授权由 `accepts()` 的规则 1–6 判定（见 `Node._op_roster`）。
        """
        def same(left: 'Roster', right: 'Roster') -> bool:
            return (left.group == right.group
                    and left.version == right.version
                    and left.content_hash == right.content_hash)

        if same(self, other):
            return True
        if our_history is not None:
            return any(same(other, item) for item in our_history[:max_depth])
        # 在 `other` 一侧找 `self`：比 `self` 新的项不可能与它相同；同版本但内容
        # 不同的候选仍需逐项比对（并发签发会产生同版本的两份候选，被丢弃的那份
        # 要靠哈希区分）。
        candidates = [item for item in (history or [])[:max_depth]
                      if item.group == self.group and item.version <= self.version]
        return any(same(self, item) for item in candidates)

    @staticmethod
    def history_chain(*rosters: Optional['Roster'], max_depth: int = 64) -> List['Roster']:
        """把若干份名单去重成一条链（`is_ancestor_of` 的 history 入参）。

        去重键是 `content_hash`（只对参与签名的字段求值，因此与"谁转发"无关）。
        传入顺序不限，函数自己按 `version` 降序整理。

        **一项硬要求：不要在名单进入链之后再改动它。** `content_hash` 是**现算**的
        （`encode_fields(self._to_fields())`），一旦签名或字段变了，这个对象在链里
        的去重键就跟着变，"同一份名单只留一份"会静默失效。实测踩到：某份名单先被
        放进链，随后才 `sign()`，于是链里出现了两份版本相同、内容哈希不同的它，
        祖先判定把**更新的那份**当成了更旧那份的祖先 —— 一个只在测试里表现为
        "断言方向反了"、在生产里表现为"多发了不该发的名单"的隐蔽缺陷。

        实现上按"先按版本排序、再用当时算出的哈希去重"两步做；因为哈希现算，
        正常使用（签名完成后再入链）不会有问题，这里只把约束写清楚。
        """
        ordered = sorted((r for r in rosters if r is not None), key=lambda r: -r.version)
        result: List['Roster'] = []
        seen = set()
        for roster in ordered[:max_depth]:
            key = roster.content_hash
            if key not in seen:
                seen.add(key)
                result.append(roster)
        return result

    # ── 验签与验证规则 ────────────────────────────────────────────────────

    def verify_signature(self) -> Tuple[bool, Optional[bytes]]:
        """尝试用群主与各管理员公钥验签，返回 (是否通过, 签名者公钥)。

        规则 3：签名者必须属于 `{owner} ∪ admins`。这里只判断"谁签的"，
        "这个人有没有资格签这份内容"由规则 4/5 判定（见 `accepts`）。
        """
        for candidate in [self.owner_key, *self.admin_keys]:
            if self.verify(candidate, self.signature):
                return True, candidate
        return False, None

    def sign(self, private_key: bytes) -> bytes:
        self.signature = super().sign(private_key)
        return self.signature

    def accepts(self, current: Optional['Roster'], now: Optional[int] = None) -> None:
        """按规则 1–6 验证"本名单能否替换 `current`"。

        通过则返回 None，不通过抛 `RecordError`（消息里带上是哪条规则判掉的）。

        `current is None` 表示本地还没有名单 —— 规则 6：直接信任带外分发的创始名单。
        注意"带外"这三个字是安全前提：创始名单必须经可信渠道（局域网配对、面对面
        二维码、用户手工核对短标识）送达。若从网络上随便收到一份名单就当创世锚，
        规则 6 就变成了任意人可建团的入口。
        """
        self.validate_structure()

        ok, signer = self.verify_signature()
        if not ok:
            raise RecordError('规则 3：名单签名无法用群主或管理员公钥验证')

        if current is None:
            # 规则 6：信任锚起点
            return

        current.validate_structure()

        # 规则 1：防回滚
        if self.version <= current.version:
            raise RecordError(f'规则 1：版本未前进（新 {self.version} <= 当前 {current.version}）')
        # 规则 2：只接受直接后继
        if self.prev != current.content_hash:
            raise RecordError('规则 2：prev 与当前名单的哈希不符（不是直接后继）')
        # 团体标识不得改变（同一份名单链只描述一个团体）
        if self.group != current.group:
            raise RecordError(f'团体标识不符：{self.group} != {current.group}')

        if signer == current.owner_key:
            # 规则 4：群主全权（含转移群主、变更管理员集合）
            return

        # 规则 5：管理员只能增删普通成员
        if signer not in current.admin_keys:
            raise RecordError('规则 5：签名者既不是当前群主也不是当前管理员')
        if self.owner_key != current.owner_key:
            raise RecordError('规则 5：管理员不得变更群主')
        if set(self.admin_keys) != set(current.admin_keys):
            raise RecordError('规则 5：管理员不得变更管理员集合（含自我提权）')

        # 规则 5 续：**既有成员的设备绑定不得被改写**。
        #
        # 只比对 owner/admins 集合是不够的："设备 → 主体"的映射完全由名单提供
        # （`transport.authorize_peer` 用 `entry_of_device(device).principal_key`），
        # 因此管理员只要把自己的设备公钥挂到群主条目下，该设备就会在全部采纳这份
        # 名单的节点上被解析成**群主主体**（`role_of` 返回 owner，ACL 的 owner 分支
        # 放行）。实测原实现在"owner/admins 一字未改、只换 owner 条目的 devices"时
        # 放行 —— 这是管理员到群主的单向提权。
        #
        # 允许的仍然是"增删普通成员"：本机名单里没有的主体可以带任意设备进来；
        # 既有主体的设备集合必须逐个相同。给已入团的人加第二台设备属于该主体的
        # 身份变更，需要群主签发（设备凭据实装后可另行放开）。
        for entry in current.members:
            incoming = self.entry_of(entry.principal_key)
            if incoming is None:
                continue                      # 删除成员是管理员的权限（规则 5 允许）
            if set(incoming.device_keys) != set(entry.device_keys):
                raise RecordError(
                    f'规则 5：管理员不得改动既有成员（{entry.name}）的设备绑定'
                    f'（设备是主体身份的凭据，需群主签发）')

    # ── 冲突收敛 ──────────────────────────────────────────────────────────

    @staticmethod
    def pick_concurrent(a: 'Roster', b: 'Roster') -> 'Roster':
        """`version` 与 `prev` 相同的两份候选，按名单哈希字典序取较小者。

        该规则是确定性的：各节点无需通信即可对"谁的后继有效"达成一致。
        """
        if (a.version, a.prev) != (b.version, b.prev):
            raise RecordError('只能对同版本、同 prev 的候选做收敛')
        return a if a.content_hash <= b.content_hash else b


# ── 签发助手：把"改名单"这件事写成受约束的操作 ──────────────────────────────

def next_roster(current: Optional[Roster], group: str, owner_key: bytes,
                members: List[RosterEntry], admin_keys: Optional[List[bytes]] = None,
                ttl_seconds: int = DEFAULT_TTL_SECONDS,
                now: Optional[int] = None) -> Roster:
    """基于 `current` 构造一份后继名单（尚未签名）。

    签名者由调用方决定；`Roster.accepts()` 会在接收端重新判定签名者资格，
    因此本函数**不做**权限检查 —— 权限是验证方的事，不是构造方的事。
    """
    now = int(time.time()) if now is None else now
    return Roster(
        group=group,
        version=1 if current is None else current.version + 1,
        prev=None if current is None else current.content_hash,
        expires=now + ttl_seconds,
        owner_key=owner_key,
        admin_keys=list(admin_keys if admin_keys is not None else (current.admin_keys if current else [])),
        members=list(members),
    )


def founding_roster(group: str, owner: 'PrincipalLike', device_keys: List[bytes],
                    ttl_seconds: int = DEFAULT_TTL_SECONDS,
                    now: Optional[int] = None) -> Roster:
    """创建团体的创始名单：群主是唯一成员，带上一台自己的设备。

    这是规则 6 的"信任锚起点"。返回的名单**已签名**（群主私钥）。
    """
    entry = RosterEntry(name=owner.name, principal_key=owner.public_key,
                        device_keys=list(device_keys))
    roster = next_roster(None, group=group, owner_key=owner.public_key, members=[entry],
                         admin_keys=[], ttl_seconds=ttl_seconds, now=now)
    roster.sign(owner.private_key)
    return roster


class PrincipalLike(Protocol):
    """`founding_roster` 需要的形状（避免 identity 与 roster 互相 import）。

    必须是 `Protocol`（结构化类型）而不是普通类：这只是"契约声明"，真实的
    `Identity.Principal` 并不继承它。写成普通类时 pyright 会报
    "Argument of type Principal cannot be assigned to parameter owner of type
    PrincipalLike"（cli.py / selftest.py 里各有一批），而运行时从来没人 isinstance
    过它 —— 声明成 Protocol 既保持零运行期影响，又让类型检查名副其实。
    """

    name: str
    public_key: bytes
    private_key: bytes


# ── 宽限策略的界面化表达 ────────────────────────────────────────────────────

def staleness_report(local: Roster, remote: Optional[Roster], now: Optional[int] = None) -> Dict[str, Any]:
    """生成"你的名单是否过期 / 与对方是否一致"的提示数据。

    这些信息**只用于提示，不阻断连接**。
    """
    now = int(time.time()) if now is None else now
    expired_days = max(0, (now - local.expires) // 86400) if local.is_expired(now) else 0
    report: Dict[str, Any] = {
        'local_version': local.version,
        'expires': local.expires,
        'expired': local.is_expired(now),
        'expired_days': int(expired_days),
        'consistent': None,
    }
    if remote is not None:
        report['remote_version'] = remote.version
        report['consistent'] = remote.content_hash == local.content_hash
        report['remote_newer'] = remote.version > local.version
        report['local_newer'] = remote.version < local.version
    return report


def describe_roster(roster: Roster) -> str:
    return pretty(roster.to_dict())
