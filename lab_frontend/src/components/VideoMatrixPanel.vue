<template>

  <div :class="['video-window', { 'is-expanded': !isVideoCollapsed }]">
    <div class="window-title">
      <span class="title-text">
        <button
          type="button"
          class="video-action-btn cam-icon-btn"
          title="Capture Screenshot"
          aria-label="Capture screenshot"
          @click="$emit('capture')"
        >
          <LabIcon name="Camera" :size="18" />
        </button>
        Live Stream
      </span>

      <dl v-if="readings.length" class="camera-readings" aria-label="Live camera temperatures">
        <div v-for="reading in readings" :key="reading.camId" class="camera-reading">
          <dt :title="reading.label">{{ reading.label }}</dt>
          <dd v-if="Number.isFinite(reading.value)"><strong>{{ reading.value.toFixed(1) }}</strong> {{ reading.unit || '°C' }}</dd>
          <dd v-else aria-label="Reading unavailable">—</dd>
        </div>
      </dl>

      <button
        type="button"
        class="video-action-btn fold-button"
        :aria-label="isVideoCollapsed ? 'Expand live stream' : 'Collapse live stream'"
        :aria-expanded="!isVideoCollapsed"
        :aria-controls="videoId"
        @click="$emit('toggle-collapse')"
      >
        <span class="arrow-icon" aria-hidden="true" :class="{ 'is-collapsed': isVideoCollapsed }">▲</span>
      </button>
    </div>

    <div :id="videoId" :inert="isVideoCollapsed" class="video-wrapper">
      <div class="multi-video-grid" :class="currentGridClass">
        <div v-for="cam in activeDisplayCells" :key="cam.id" class="grid-cell">

          <div class="cam-label">{{ cam.name }}</div>

          <button
            v-if="!cam.isPlaceholder"
            class="cam-rotate-btn"
            :title="`Rotate image for VLM by ${camRotation[cam.id] || 0}°`"
            @click="$emit('rotate', cam.id)"
          >{{ camRotation[cam.id] || 0 }}°</button>

          <template v-if="runStream[cam.id]">
            <div class="cell-placeholder"><LabIcon name="Caution" :size="14" gap="8" />Offline</div>
            <img
              v-if="cam.url"
              :src="`${cam.url}&_=${streamNonce}`"
              :style="{ transform: `rotate(${camRotation[cam.id] || 0}deg)` }"
              @error="($event.target as HTMLElement).style.display='none'"
              @load="($event.target as HTMLElement).style.display='block'"
            />
          </template>
          <template v-else>
            <div class="video-placeholder" style="display: flex; height: 100%; justify-content: center; align-items: center; text-align: center; padding: 10px; box-sizing: border-box;">
              <LabIcon name="Caution" :size="14" gap="8" color="#E6A23C" /> Awaiting connection...
            </div>
          </template>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import type { PropType } from 'vue'
import type { Row } from '../types/ui'
import { useId } from 'vue'
import LabIcon from './LabIcon.vue'

const videoId = useId()

defineProps({
  readings: { type: Array as PropType<Row[]>, default: () => [] },
  activeDisplayCells: { type: Array as PropType<Row[]>, required: true },
  runStream: { type: Object as PropType<Row>, required: true },
  streamNonce: { type: Number, default: 0 },
  camRotation: { type: Object as PropType<Row>, required: true },
  currentGridClass: { type: String, default: 'grid-4' },
  isVideoCollapsed: { type: Boolean, required: true }
})

defineEmits(['capture', 'rotate', 'toggle-collapse'])
</script>

<style scoped>
.video-window {
  padding: 5px 10px 5px 10px !important;
  margin-bottom: 10px;
  border-radius: 2px;
  --fold-duration: 220ms;
  flex: 0 0 0px;
  min-height: min-content;
  transition: flex-basis var(--fold-duration) ease-in-out;
  display: flex;
  flex-direction: column;
}

.video-window.is-expanded {
  flex-basis: max(200px, 45%);
}

.window-title {
  gap: 10px;
}

.window-title .title-text {
  display: flex;
  align-items: center;
  gap: 4px;
  white-space: nowrap;
  margin-right: auto;
}

.camera-readings {
  display: flex;
  overflow-x: auto;
  scrollbar-width: none;
  align-items: baseline;
  gap: 4px 14px;
  min-width: 0;
  margin: 0;
  font-size: 12px;
  letter-spacing: normal;
  line-height: 1.4;
  font-weight: 400;
  color: var(--el-text-color-regular);
}

.camera-reading {
  flex: none;
  display: inline-flex;
  align-items: baseline;
  gap: 5px;
  max-width: 100%;
  min-width: 0;
}

.camera-reading dt {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.camera-reading dd {
  margin: 0;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}

.camera-reading strong {
  color: var(--el-text-color-primary);
  font-size: 15px;
  font-weight: 600;
}

.fold-button {
  flex: none;
}

.video-wrapper {
  flex: 1;
  contain: size;
  min-height: 0;
  display: flex;
  justify-content: center;
  align-items: center;
  background: #000000 !important;
  border-radius: 2px;
  overflow: hidden;
  visibility: hidden;
  transition: visibility 0s var(--fold-duration);
}

.video-window.is-expanded .video-wrapper {
  visibility: visible;
  transition-delay: 0s;
}

.video-wrapper img {
  width: 100%;
  height: 100%;
  object-fit: contain;
}

.video-placeholder {
  font-size: 12px;
  color: #555555;
}

.multi-video-grid {
  display: grid;
  gap: 8px;
  width: 100%;
  height: 100%;
  padding: 8px;
  box-sizing: border-box;
  background: #ffffff !important;
  border-radius: 2px;
  transition: all 0.3s cubic-bezier(0.25, 0.8, 0.25, 1);
}

.grid-1 { grid-template-columns: 1fr; grid-template-rows: 1fr; }
.grid-2 { grid-template-columns: repeat(2, 1fr); grid-template-rows: 1fr; }
.grid-4 { grid-template-columns: repeat(2, 1fr); grid-template-rows: repeat(2, 1fr); }
.grid-6 { grid-template-columns: repeat(3, 1fr); grid-template-rows: repeat(2, 1fr); gap: 6px; }

.grid-6 .cam-label {
  font-size: 10px;
  padding: 1px 4px;
  top: 4px;
  left: 4px;
}

.grid-cell {
  position: relative;
  background: #111;
  border-radius: 4px;
  border: 1px solid #333;
  overflow: hidden;
  display: flex;
  justify-content: center;
  align-items: center;
}

.grid-cell img {
  width: 100%;
  height: 100%;
  object-fit: contain;
  z-index: 1;
}

.cam-label {
  position: absolute;
  top: 6px;
  left: 6px;
  background: rgba(0, 0, 0, 0.7);
  color: #fff;
  font-size: 11px;
  padding: 2px 6px;
  border-radius: 2px;
  z-index: 10;
  border: 1px solid rgba(255,255,255,0.2);
}

.cam-rotate-btn {
  position: absolute;
  top: 6px;
  right: 6px;
  z-index: 10;
  padding: 2px 7px;
  font-size: 11px;
  line-height: 1.4;
  color: #fff;
  background: rgba(0, 0, 0, 0.55);
  border: 1px solid rgba(255, 255, 255, 0.25);
  border-radius: 4px;
  cursor: pointer;
  transition: background 0.15s, border-color 0.15s;
}
.cam-rotate-btn:hover {
  background: rgba(64, 158, 255, 0.75);
  border-color: #409eff;
}

.cell-placeholder {
  position: absolute;
  color: #555;
  font-size: 12px;
  z-index: 0;
}

.cam-icon-btn {
  margin-right: 2px !important;
  cursor: pointer;
}

.video-action-btn {
  width: 22px !important;
  height: 22px !important;
  padding: 0 !important;
  min-height: auto !important;
  border: none !important;
  background: transparent !important;
  cursor: pointer;
  color: #606266 !important;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: 4px !important;
  transition: all 0.2s ease;
}

.video-action-btn span {
  font-size: 13px;
  line-height: 1;
}

.video-action-btn:hover {
  color: #303133 !important;
  background-color: rgba(0, 0, 0, 0.06) !important;
}

.arrow-icon {
  display: inline-block;
  transition: transform 0.2s ease;
}
.arrow-icon.is-collapsed {
  transform: rotate(180deg);
}

@media (prefers-reduced-motion: reduce) {
  .video-window { --fold-duration: 0s; }
  .arrow-icon { transition: none; }
}

html.light .video-window { background: #ffffff; border: 1px solid #e4e7ed; border-radius: 2px; }
html.light .window-title { color: #3d4a5c; border-bottom: 1px solid #f0f0f0; }

html.dark .video-window { background: #161616; border: 1px solid #282828; border-radius: 2px; }
html.dark .window-title { color: #e5e7eb; border-bottom: 1px solid #222222; }
html.dark .multi-video-grid { background: #000000 !important; }

html.dark .video-action-btn { color: rgba(255, 255, 255, 0.45) !important; }
html.dark .video-action-btn:hover { color: #ffffff !important; background-color: rgba(255, 255, 255, 0.08) !important; }
</style>
