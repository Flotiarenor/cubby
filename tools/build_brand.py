# -*- coding: utf-8 -*-
"""由品牌母版生成主应用图标与 3 档 DPI 安装器向导图。

母版来源
--------
1. `res/brand/source/cubby-master.png` —— 512×512 透明底主图标母版（≥ 32px 与向导图用）；
2. `res/brand/source/cubby-small.png` —— 128×128 透明底极简小尺寸母版（16/20/24px 任务栏用，
   去除内部细节以保证极小像素下仍清晰锐利）。

产出
----
1. `res/brand/cubby-blue.ico` —— 1 份多尺寸主图标 ICO（9 档）；
2. `res/brand/png/cubby-blue-<尺寸>.png` —— 8 档 PNG 导出（Linux 窗口图标、关于页、README 用）；
3. `docs/Releases/installer-banner-<档>.png` —— Inno Setup 向导左侧大图（3 档 DPI）；
4. `docs/Releases/installer-small-<档>.png` —— 向导右上角小图（3 档 DPI）。

校验口径
--------
- `--check-icons`：逐像素比对图标（PNG 比尺寸 + RGBA；ICO 比帧集合与逐帧 RGBA），不读字体，
  任何平台都能跑（CI 的 lint 用这条）；
- `--check-banners`：向导图形态校验（存在、可解码、尺寸等于 3 档 DPI），不读字体（CI 用这条）；
- `--check`：图标逐像素 + 向导图逐字节（向导图使用 Windows 系统字体，仅本机 Windows 提交前跑）。

用法
----
    venv/Scripts/python tools/build_brand.py                   # 生成全部产物（要 Windows 字体）
    venv/Scripts/python tools/build_brand.py --check           # 图标比像素 + 向导图比字节（本地提交前，Windows）
    venv/Scripts/python tools/build_brand.py --check-icons     # 逐像素校验图标（不读字体，任何平台）
    venv/Scripts/python tools/build_brand.py --check-banners   # 向导图形态：存在/可解码/尺寸（不读字体）
"""
from __future__ import annotations

import argparse
import io
import math
import struct
import sys
from collections.abc import Callable
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BRAND_DIR = PROJECT_ROOT / 'res' / 'brand'
SOURCE_DIR = BRAND_DIR / 'source'
PNG_DIR = BRAND_DIR / 'png'
RELEASE_DIR = PROJECT_ROOT / 'docs' / 'Releases'

MASTER_ICON_PATH = SOURCE_DIR / 'cubby-master.png'
SMALL_ICON_PATH = SOURCE_DIR / 'cubby-small.png'

FONT_CN_BOLD = 'C:/Windows/Fonts/msyhbd.ttc'
FONT_LATIN = 'C:/Windows/Fonts/segoeui.ttf'

ICON_NAME = 'cubby-blue'
ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
PNG_SIZES = (16, 24, 32, 48, 64, 128, 256, 512)
BANNER_DPI = {'100': (202, 386), '125': (269, 515), '150': (336, 643)}
SMALL_DPI = {'100': (58, 58), '125': (77, 77), '150': (97, 97)}

# 向导图底色：与 docs/Releases/cubby.iss 的 WizardImageBackColor / WizardSmallImageBackColor 保持一致。
WIZARD_BACK = (18, 22, 30)  # #12161E
INK_PRIMARY = (237, 242, 250)
INK_MUTED = (139, 149, 165)


def _mix(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return (
        round(a[0] + (b[0] - a[0]) * t),
        round(a[1] + (b[1] - a[1]) * t),
        round(a[2] + (b[2] - a[2]) * t),
    )


def _load_source(path: Path) -> Image.Image:
    if not path.is_file():
        raise FileNotFoundError(f'缺少品牌母版图像：{_label(path)}')
    with Image.open(path) as img:
        return img.convert('RGBA')


def render_icon(size: int) -> Image.Image:
    """从母版生成指定尺寸的透明底主图标；≤ 24px 使用极简小尺寸母版。"""
    source_path = SMALL_ICON_PATH if size <= 24 and SMALL_ICON_PATH.is_file() else MASTER_ICON_PATH
    source = _load_source(source_path)
    if source.size == (size, size):
        return source
    return source.resize((size, size), Image.Resampling.LANCZOS)


def _ico_bytes() -> bytes:
    blobs: list[tuple[int, bytes]] = []
    for size in ICO_SIZES:
        buf = io.BytesIO()
        render_icon(size).save(buf, format='PNG')
        blobs.append((size, buf.getvalue()))
    out = struct.pack('<HHH', 0, 1, len(blobs))
    offset = 6 + 16 * len(blobs)
    dirs = b''
    for size, data in blobs:
        v = size if size < 256 else 0
        dirs += struct.pack('<BBBBHHII', v, v, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    return out + dirs + b''.join(data for _, data in blobs)


def _draw_radial_glow(canvas: Image.Image, cx: float, cy: float, rx: float, ry: float,
                      color: tuple[int, int, int], peak_alpha: float) -> None:
    """在中上部叠一层柔和径向环境光，边缘衰减至 0，保证四边与底色无缝衔接。"""
    w, h = canvas.size
    glow = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    px = glow.load()
    assert px is not None
    x0 = max(0, int(cx - rx))
    x1 = min(w, int(cx + rx) + 1)
    y0 = max(0, int(cy - ry))
    y1 = min(h, int(cy + ry) + 1)
    for y in range(y0, y1):
        ny = (y - cy) / ry
        ny2 = ny * ny
        for x in range(x0, x1):
            nx = (x - cx) / rx
            d2 = nx * nx + ny2
            if d2 >= 1.0:
                continue
            falloff = (1.0 - d2) ** 2.2
            alpha = round(peak_alpha * falloff * 255)
            if alpha > 0:
                px[x, y] = (color[0], color[1], color[2], alpha)
    canvas.alpha_composite(glow)


def _draw_subtle_grid(canvas: Image.Image, cx: float, cy: float, radius: float, step: int) -> None:
    """在图标背后叠一层极淡的细网格底纹，呼应“格子铺”概念并在四周平滑淡出。"""
    w, h = canvas.size
    grid = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(grid)
    line_color = (148, 163, 184, 20)
    for x in range(step // 2, w, step):
        d.line([(x, 0), (x, h)], fill=line_color, width=1)
    for y in range(step // 2, h, step):
        d.line([(0, y), (w, y)], fill=line_color, width=1)

    mask = Image.new('L', (w, h), 0)
    mpx = mask.load()
    assert mpx is not None
    for y in range(h):
        dy = (y - cy) / radius
        dy2 = dy * dy
        for x in range(w):
            dx = (x - cx) / radius
            d2 = dx * dx + dy2
            if d2 < 1.0:
                mpx[x, y] = round(((1.0 - math.sqrt(d2)) ** 1.6) * 255)
    alpha = Image.composite(grid.getchannel('A'), Image.new('L', (w, h), 0), mask)
    grid.putalpha(alpha)
    canvas.alpha_composite(grid)


def _draw_gradient_bar(canvas: Image.Image, x0: int, y0: int, x1: int, y1: int) -> None:
    """底部细渐变强调光条（晴空蓝 → 靛蓝紫 → 青碧）。"""
    w = max(1, x1 - x0)
    h = max(1, y1 - y0)
    bar = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(bar)
    c_left = (59, 130, 246)
    c_mid = (99, 102, 241)
    c_right = (20, 184, 166)
    for x in range(w):
        t = x / max(1, w - 1)
        color = _mix(c_left, c_mid, t * 2) if t < 0.5 else _mix(c_mid, c_right, (t - 0.5) * 2)
        d.line([(x, 0), (x, h)], fill=(*color, 235))
    mask = Image.new('L', (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, w - 1, h - 1], radius=max(1, h // 2), fill=255)
    bar.putalpha(mask)
    canvas.alpha_composite(bar, (x0, y0))


def render_banner(w: int, h: int) -> Image.Image:
    """向导左侧大图：深炭基底 + 径向柔光与极淡网格 + 居中主图标 + 干净字标。"""
    ss = 2
    W, H = w * ss, h * ss
    canvas = Image.new('RGBA', (W, H), (*WIZARD_BACK, 255))

    icon_cx = W / 2.0
    icon_cy = H * 0.35
    _draw_radial_glow(canvas, icon_cx - W * 0.08, icon_cy - H * 0.04, W * 0.48, H * 0.28, (59, 130, 246), 0.16)
    _draw_radial_glow(canvas, icon_cx + W * 0.10, icon_cy + H * 0.04, W * 0.44, H * 0.24, (99, 102, 241), 0.13)
    _draw_subtle_grid(canvas, icon_cx, icon_cy, radius=W * 0.54, step=max(12, W // 14))

    icon_size = round(W * 0.50)
    icon_x = (W - icon_size) // 2
    icon_y = round(icon_cy - icon_size / 2)

    # 图标柔和投影
    shadow = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    shadow_pad = int(icon_size * 0.08)
    sd.rounded_rectangle(
        [
            icon_x + shadow_pad,
            icon_y + int(icon_size * 0.16),
            icon_x + icon_size - shadow_pad,
            icon_y + icon_size + int(icon_size * 0.12),
        ],
        radius=int(icon_size * 0.24),
        fill=(0, 0, 0, 140),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=max(6, icon_size // 12)))
    canvas.alpha_composite(shadow)

    icon = render_icon(icon_size)
    canvas.alpha_composite(icon, (icon_x, icon_y))

    d = ImageDraw.Draw(canvas)
    d.text(
        (W // 2, int(H * 0.655)),
        '格子铺',
        font=ImageFont.truetype(FONT_CN_BOLD, int(W * 0.125)),
        fill=INK_PRIMARY,
        anchor='mm',
    )
    d.text(
        (W // 2, int(H * 0.720)),
        'C U B B Y',
        font=ImageFont.truetype(FONT_LATIN, int(W * 0.052)),
        fill=INK_MUTED,
        anchor='mm',
    )

    bar_w = int(W * 0.26)
    bar_h = max(3, int(H * 0.0055))
    bar_y = int(H * 0.768)
    _draw_gradient_bar(canvas, (W - bar_w) // 2, bar_y, (W + bar_w) // 2, bar_y + bar_h)

    return canvas.convert('RGB').resize((w, h), Image.Resampling.LANCZOS)


def render_small_banner(w: int, h: int) -> Image.Image:
    """向导右上角小图：深炭底色 + 居中主图标（留安全边距）。"""
    canvas = Image.new('RGBA', (w, h), (*WIZARD_BACK, 255))
    icon_size = max(16, round(min(w, h) * 0.84))
    icon = render_icon(icon_size)
    canvas.alpha_composite(icon, ((w - icon_size) // 2, (h - icon_size) // 2))
    return canvas.convert('RGB')


def build_icon_outputs() -> dict[Path, bytes]:
    """主图标产物：1 份多尺寸 ICO + 8 份 PNG。"""
    outputs: dict[Path, bytes] = {
        BRAND_DIR / f'{ICON_NAME}.ico': _ico_bytes(),
    }
    for size in PNG_SIZES:
        buf = io.BytesIO()
        render_icon(size).save(buf, format='PNG')
        outputs[PNG_DIR / f'{ICON_NAME}-{size}.png'] = buf.getvalue()
    return outputs


def build_banner_outputs() -> dict[Path, bytes]:
    """安装器向导图：3 档 DPI 的大图与小图。"""
    outputs: dict[Path, bytes] = {}
    for tag, (w, h) in BANNER_DPI.items():
        buf = io.BytesIO()
        render_banner(w, h).save(buf, format='PNG')
        outputs[RELEASE_DIR / f'installer-banner-{tag}.png'] = buf.getvalue()
    for tag, (w, h) in SMALL_DPI.items():
        buf = io.BytesIO()
        render_small_banner(w, h).save(buf, format='PNG')
        outputs[RELEASE_DIR / f'installer-small-{tag}.png'] = buf.getvalue()
    return outputs


def build_outputs() -> dict[Path, bytes]:
    """全部产物（生成模式用；`--check` 也等价于分别校验上面两组）。"""
    outputs = build_icon_outputs()
    outputs.update(build_banner_outputs())
    return outputs


def _label(path: Path) -> str:
    try:
        return path.relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


def _check_outputs(build: Callable[[], dict[Path, bytes]], what: str) -> int:
    outputs = build()
    stale = [path for path, data in outputs.items()
             if not path.is_file() or path.read_bytes() != data]
    if stale:
        for path in stale:
            print(f'[error] {_label(path)} 与生成脚本不一致', file=sys.stderr)
        print('        运行 venv/Scripts/python tools/build_brand.py 重新生成', file=sys.stderr)
        return 1
    print(f'brand: OK（{what}：{len(outputs)} 份产物均与脚本一致）')
    return 0


def _ico_frames(image: Image.Image) -> dict[tuple[int, int], bytes] | None:
    ico = getattr(image, 'ico', None)
    if ico is None:
        return None
    return {size: ico.getimage(size).convert('RGBA').tobytes() for size in ico.sizes()}


def _same_icon_pixels(generated: bytes, committed: bytes) -> bool:
    try:
        with (
            Image.open(io.BytesIO(generated)) as gen_img,
            Image.open(io.BytesIO(committed)) as com_img,
        ):
            if gen_img.format != com_img.format:
                return False
            if gen_img.format == 'ICO':
                gen_frames = _ico_frames(gen_img)
                return gen_frames is not None and gen_frames == _ico_frames(com_img)
            if gen_img.size != com_img.size:
                return False
            return gen_img.convert('RGBA').tobytes() == com_img.convert('RGBA').tobytes()
    except (OSError, ValueError, SyntaxError):
        return False


def _icon_matches(path: Path, generated: bytes) -> bool:
    try:
        committed = path.read_bytes()
    except OSError:
        return False
    return _same_icon_pixels(generated, committed)


def _check_icons() -> int:
    outputs = build_icon_outputs()
    stale = [path for path, data in outputs.items() if not _icon_matches(path, data)]
    if stale:
        for path in stale:
            print(f'[error] {_label(path)} 与生成脚本不一致（按解码后的像素比对）',
                  file=sys.stderr)
        print('        运行 venv/Scripts/python tools/build_brand.py 重新生成', file=sys.stderr)
        return 1
    print(f'brand: OK（主图标：{len(outputs)} 份产物像素均与母版一致）')
    return 0


def _png_shape_error(path: Path, expected: tuple[int, int]) -> str | None:
    rel = _label(path)
    if not path.is_file():
        return f'缺少向导图：{rel}'
    try:
        with Image.open(path) as image:
            size = image.size
            image.verify()
    except Exception as exc:
        return f'向导图无法解码：{rel}（{type(exc).__name__}: {exc}）'
    if size != expected:
        return (f'向导图尺寸不对：{rel} 是 {size[0]}×{size[1]}，'
                f'应为 {expected[0]}×{expected[1]}')
    return None


def _check_banner_shape() -> int:
    problems: list[str] = []
    count = 0
    for tag, (w, h) in BANNER_DPI.items():
        count += 1
        problem = _png_shape_error(RELEASE_DIR / f'installer-banner-{tag}.png', (w, h))
        if problem:
            problems.append(problem)
    for tag, (w, h) in SMALL_DPI.items():
        count += 1
        problem = _png_shape_error(RELEASE_DIR / f'installer-small-{tag}.png', (w, h))
        if problem:
            problems.append(problem)
    if problems:
        for problem in problems:
            print(f'[error] {problem}', file=sys.stderr)
        print('        重新生成：venv/Scripts/python tools/build_brand.py', file=sys.stderr)
        return 1
    print(f'brand: OK（安装器向导图：{count} 份文件存在、可解码、尺寸正确）')
    return 0


def _check_banner_bytes() -> int:
    try:
        return _check_outputs(build_banner_outputs, '安装器向导图')
    except OSError as exc:
        print('[error] 打不开渲染向导图用的系统字体：'
              f'{FONT_CN_BOLD} / {FONT_LATIN}（{exc}）\n'
              '        --check 的向导图那一半只在本机（Windows）提交前跑；'
              'CI 用 --check-banners 做形态校验，不需要字体。',
              file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description='由母版生成主应用图标与 3 档 DPI 安装器向导图；--check* 只校验、不写文件')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true',
                      help='校验全部产物：图标逐像素、向导图逐字节；向导图读系统字体，仅本机 Windows')
    mode.add_argument('--check-icons', action='store_true',
                      help='逐像素校验图标（不读字体、不比字节，任何平台都能跑；CI 的 lint 用这条）')
    mode.add_argument('--check-banners', action='store_true',
                      help='校验安装器向导图的形态：存在、可解码、尺寸正确（不读字体；CI 的 lint 用这条）')
    args = parser.parse_args(argv)

    if args.check_icons:
        return _check_icons()
    if args.check_banners:
        return _check_banner_shape()
    if args.check:
        code = _check_icons()
        if code:
            return code
        return _check_banner_bytes()

    outputs = build_outputs()
    for path, data in outputs.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    print(f'brand: 已生成 {len(outputs)} 份产物（主图标 + 向导图 {len(BANNER_DPI)} 档）')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
