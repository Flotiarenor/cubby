<!--This product includes software developed by Flotiarenor. Copyright 2026 Flotiarenor-->
<script setup lang="ts">
/**
 * 壳级二态开关。
 *
 * 几何与动效集中在这一处（36×20 轨道、16px 圆、2px 内边距、16px 行程、
 * 0.12s 位移），字段/schema 只描述状态，不再各写一份轨道和滑块。
 * 尺寸可通过 `--shell-switch-*` 自定义属性整体缩放或改色；关闭态轨道/滑块
 * 使用对比度不低于 3:1 的 token，并带强制颜色（forced-colors）适配。
 */
const props = withDefaults(defineProps<{
  modelValue: boolean
  label?: string
  title?: string
  disabled?: boolean
  /** 给按钮用的 id：调用方用 `<label for>` 关联可见标签时传入。 */
  controlId?: string
}>(), {
  label: '',
  title: '',
  disabled: false,
  controlId: '',
})

const emit = defineEmits<{
  (e: 'update:modelValue', value: boolean): void
  (e: 'change', value: boolean): void
}>()

function toggle(): void {
  if (props.disabled) return
  const next = !props.modelValue
  emit('update:modelValue', next)
  emit('change', next)
}
</script>

<template>
  <span class="shell-switch" :class="{ 'is-disabled': disabled }">
    <button
      type="button"
      class="shell-switch-control"
      role="switch"
      :id="controlId || undefined"
      :aria-checked="modelValue"
      :aria-label="label || undefined"
      :title="title || undefined"
      :disabled="disabled"
      @click="toggle"
    >
      <span class="shell-switch-thumb" aria-hidden="true"></span>
    </button>
    <span v-if="$slots.default" class="shell-switch-label" @click="toggle"><slot /></span>
  </span>
</template>

<style>
.shell-switch {
  /* 尺寸与行程：改 width/height/padding/thumb 即可缩放，行程自动计算。 */
  --shell-switch-width: 36px;
  --shell-switch-height: 20px;
  --shell-switch-padding: 2px;
  --shell-switch-thumb: 16px;
  --shell-switch-travel: calc(
    var(--shell-switch-width) - 2 * var(--shell-switch-padding) - var(--shell-switch-thumb)
  );
  --shell-switch-duration: 0.12s;
  --shell-switch-gap: 8px;
  /* 配色；默认跟随壳主题。关闭态轨道用 --text-secondary、滑块用 --bg-surface：
     亮色下轨道对 --bg-app/--bg-surface 为 4.23/4.69:1、滑块对轨道 4.69:1；
     暗色下为 6.15/5.62:1、滑块对轨道 5.62:1，均不低于 3:1。 */
  --shell-switch-track: var(--text-secondary);
  --shell-switch-track-checked: var(--accent);
  --shell-switch-thumb-off: var(--bg-surface);
  --shell-switch-thumb-checked: var(--text-on-accent);

  display: inline-flex;
  align-items: center;
  gap: var(--shell-switch-gap);
  vertical-align: middle;
}
.shell-switch-control {
  box-sizing: border-box;
  position: relative;
  display: flex;
  align-items: center;
  flex: 0 0 auto;
  width: var(--shell-switch-width);
  height: var(--shell-switch-height);
  padding: var(--shell-switch-padding);
  border: 0;
  border-radius: 999px;
  background: var(--shell-switch-track);
  cursor: pointer;
}
.shell-switch-control[aria-checked='true'] {
  background: var(--shell-switch-track-checked);
}
.shell-switch-control:disabled {
  cursor: default;
  opacity: 0.5;
}
.shell-switch-control:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
.shell-switch-thumb {
  display: block;
  flex: 0 0 auto;
  box-sizing: border-box;
  width: var(--shell-switch-thumb);
  height: var(--shell-switch-thumb);
  border-radius: 50%;
  background: var(--shell-switch-thumb-off);
  transition: transform var(--shell-switch-duration) ease;
}
.shell-switch-control[aria-checked='true'] .shell-switch-thumb {
  transform: translateX(var(--shell-switch-travel));
  background: var(--shell-switch-thumb-checked);
}
.shell-switch-label {
  font-size: 13px;
  color: var(--text-secondary);
  cursor: pointer;
  user-select: none;
}
/* 禁用态标签与按钮同步降透明度，且不再显示可点的手型。 */
.shell-switch.is-disabled .shell-switch-label {
  cursor: default;
  opacity: 0.5;
}
@media (prefers-reduced-motion: reduce) {
  .shell-switch-thumb { transition: none; }
}
/* 强制颜色（Windows 高对比）：轨道/滑块改用系统色，关闭/开启靠填充与位移同时表达。 */
@media (forced-colors: active) {
  .shell-switch-control {
    forced-color-adjust: none;
    outline: 1px solid ButtonText;
    outline-offset: -1px;
    background: ButtonFace;
  }
  .shell-switch-control[aria-checked='true'] { background: Highlight; }
  .shell-switch-thumb {
    forced-color-adjust: none;
    background: ButtonText;
  }
  .shell-switch-control[aria-checked='true'] .shell-switch-thumb { background: HighlightText; }
  .shell-switch-control:focus-visible { outline: 2px solid Highlight; outline-offset: 2px; }
}
</style>
