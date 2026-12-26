// 现代主题预设与亮/暗切换清理补丁的契约用例（shell/frontend/src/core/theme-presets.ts）。
//
// 用法：node --experimental-strip-types tests/js/shell_theme_presets.mjs
import assert from 'node:assert/strict';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..', '..');
const PRESETS_PATH = path.join(ROOT, 'shell', 'frontend', 'src', 'core', 'theme-presets.ts');
const VAR_RULES_PATH = path.join(ROOT, 'shell', 'frontend', 'src', 'core', 'var-rules.ts');

const presets = await import(pathToFileURL(PRESETS_PATH).href);
const rules = await import(pathToFileURL(VAR_RULES_PATH).href);

let failed = 0;
function check(name, fn) {
  try {
    fn();
    console.log(`  PASS  ${name}`);
  } catch (e) {
    failed++;
    console.log(`  FAIL  ${name} — ${e.message}`);
  }
}

function relativeLuminance(hex) {
  const m = /^#([0-9a-fA-F]{6})$/.exec(hex.trim());
  assert.ok(m, `必须是 6 位十六进制颜色: ${hex}`);
  const channels = [0, 2, 4].map(i => parseInt(m[1].slice(i, i + 2), 16) / 255);
  const linear = channels.map(c => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2];
}

function contrastRatio(fg, bg) {
  const l1 = relativeLuminance(fg);
  const l2 = relativeLuminance(bg);
  return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
}

check('全部预设 id 唯一且所有变量通过 var-rules 校验', () => {
  const ids = new Set();
  for (const preset of presets.THEME_PRESETS) {
    assert.ok(!ids.has(preset.id), `重复预设 id: ${preset.id}`);
    ids.add(preset.id);
    assert.ok(preset.theme === 'light' || preset.theme === 'dark', `非法主题模式: ${preset.theme}`);
    for (const [k, v] of Object.entries(preset.vars)) {
      assert.ok(rules.isValidVarName(k), `${preset.id} 非法变量名: ${k}`);
      assert.ok(rules.isStorableVarValue(v), `${preset.id} 非法变量值: ${k}=${v}`);
    }
  }
  for (const accent of presets.ACCENT_PRESETS) {
    assert.ok(rules.isStorableVarValue(accent.accent), `非法强调色: ${accent.accent}`);
    assert.ok(rules.isStorableVarValue(accent.hover), `非法悬停强调色: ${accent.hover}`);
  }
});

check('切换主题模式的清理补丁仅清除表面配色键，不碰布局、玻璃和强调色', () => {
  const cleanup = presets.buildThemeSwitchCleanupPatch();
  for (const key of presets.THEME_SURFACE_KEYS) {
    assert.equal(cleanup[key], null, `${key} 应置为 null 以清除旧模式覆盖`);
  }
  for (const preserved of ['--accent', '--accent-hover', '--nav-width', '--sub-sidebar-width',
                           '--radius', '--glass-alpha', '--glass-blur', '--plugin-glass-image-viewer']) {
    assert.equal(preserved in cleanup, false, `切模式不应清除 ${preserved}`);
  }
});

check('恢复默认补丁把全部外观键置为 null，而非写死具体颜色值', () => {
  const reset = presets.buildResetAppearancePatch();
  assert.ok(Object.keys(reset).length >= presets.THEME_SURFACE_KEYS.length);
  for (const [key, value] of Object.entries(reset)) {
    assert.equal(value, null, `恢复默认时 ${key} 必须是 null，不能写死当前主题颜色`);
  }
  assert.equal('--glass-alpha' in reset, false, '外观恢复默认不应清除背景页的玻璃参数');
  assert.equal('--sub-sidebar-width' in reset, false, '内边栏宽度有独立复位按钮');
});

check('应用预设后能精确匹配，且单换强调色或布局尺寸仍保持预设高亮', () => {
  for (const preset of presets.THEME_PRESETS) {
    const patch = presets.buildPresetVarsPatch(preset);
    const colors = {};
    for (const [k, v] of Object.entries(patch)) {
      if (v !== null) colors[k] = v;
    }
    assert.equal(presets.matchThemePresetId(preset.theme, colors), preset.id);
    // 叠加强调色与布局尺寸不影响预设识别
    colors['--accent'] = '#e11d48';
    colors['--accent-hover'] = '#be123c';
    colors['--nav-width'] = '240px';
    colors['--radius'] = '12px';
    assert.equal(presets.matchThemePresetId(preset.theme, colors), preset.id);
  }
  // 自定义表面色后不应误判为默认预设
  assert.equal(presets.matchThemePresetId('dark', { '--bg-app': '#123456' }), null);
});

check('所有带自定义表面色的预设均满足正文 ≥ 4.5:1 且次要文本/开关轨道 ≥ 3.0:1', () => {
  for (const preset of presets.THEME_PRESETS) {
    if (!Object.keys(preset.vars).length) continue;
    const { '--bg-app': bgApp, '--bg-surface': bgSurface,
            '--text-primary': textPrimary, '--text-secondary': textSecondary } = preset.vars;
    assert.ok(contrastRatio(textPrimary, bgApp) >= 4.5, `${preset.id} 主文本/底色对比度不足 4.5`);
    assert.ok(contrastRatio(textPrimary, bgSurface) >= 4.5, `${preset.id} 主文本/面板对比度不足 4.5`);
    assert.ok(contrastRatio(textSecondary, bgApp) >= 3.0, `${preset.id} 次要文本/底色对比度不足 3.0`);
    assert.ok(contrastRatio(textSecondary, bgSurface) >= 3.0, `${preset.id} 次要文本/面板对比度不足 3.0`);
  }
});

console.log(failed ? `\nshell_theme_presets: ${failed} 项失败` : '\nshell_theme_presets: 全部通过');
process.exit(failed ? 1 : 0);
