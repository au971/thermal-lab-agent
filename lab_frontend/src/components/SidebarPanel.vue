<template>

  <el-aside :width="isCollapse ? '40px' : 'var(--expanded-width)'" class="lab-aside" :class="{ 'is-collapsed': isCollapse }">

    <div class="aside-toggle-bar">
      <el-button type="text" class="collapse-btn" :aria-expanded="!isCollapse"
        :aria-label="isCollapse ? 'Expand sidebar' : 'Collapse sidebar'" @click="$emit('toggle-collapse')">
        <LabIcon :name="isCollapse ? 'Right' : 'Left'" :size="18" />
      </el-button>
    </div>

    <div class="sidebar-viewport" :inert="isCollapse">

      <div class="aside-header-brand">
        <div class="brand-left">
          <span class="brand-title" style="font-weight: bold; font-size: 16px;">
            Thermal Lab Agent
          </span>
        </div>
        <el-dropdown trigger="click" @command="$emit('theme-command', $event)">
          <span class="theme-trigger">
            <LabIcon :name="themeIconName" :size="14" />
            <LabIcon name="Down" :size="12" />
          </span>
          <template #dropdown>
            <el-dropdown-menu>
              <el-dropdown-item command="light">
                <span style="display: inline-flex; align-items: center; gap: 6px;"><LabIcon name="SunOne" :size="14" />Light</span>
              </el-dropdown-item>
              <el-dropdown-item command="dark">
                <span style="display: inline-flex; align-items: center; gap: 6px;"><LabIcon name="Moon" :size="14" />Dark</span>
              </el-dropdown-item>
              <el-dropdown-item command="auto">
                <span style="display: inline-flex; align-items: center; gap: 6px;"><LabIcon name="Contrast" :size="14" />Auto</span>
              </el-dropdown-item>
            </el-dropdown-menu>
          </template>
        </el-dropdown>
      </div>

      <!-- Scrollable card area below -->
      <div class="aside-content">

        <SidebarPowerLaserCard v-bind="($attrs as any)" />
        <SidebarPlanCard v-bind="($attrs as any)" />
        <SidebarCameraCard v-bind="($attrs as any)" />
        <SidebarEnvironmentCard v-bind="($attrs as any)" />

      </div>
    </div>
  </el-aside>
</template>

<script setup lang="ts">
import LabIcon from './LabIcon.vue'
import SidebarPowerLaserCard from './SidebarPowerLaserCard.vue'
import SidebarPlanCard from './SidebarPlanCard.vue'
import SidebarCameraCard from './SidebarCameraCard.vue'
import SidebarEnvironmentCard from './SidebarEnvironmentCard.vue'

// The sidebar shell: collapse toggle, brand and theme menu, and the four
// cards. Everything else App passes (device, plan, camera, VLM and email
// props, v-models and events) goes to the cards through $attrs; each card
// declares the props and events it uses.
defineOptions({ inheritAttrs: false })

defineProps({
  isCollapse: { type: Boolean, required: true },
  themeIconName: { type: String, required: true }
})
defineEmits(['toggle-collapse', 'theme-command'])
</script>

<style scoped>
.lab-aside {
  --expanded-width: 260px;
  position: relative;
  display: flex;
  flex-direction: column;
  overflow: visible !important;
  transition: width 220ms ease-in-out;
  border-right: 1px solid var(--el-border-color-light);
  background-color: var(--el-bg-color);
  box-sizing: border-box;
}
.aside-header-brand {
  flex-shrink: 0;
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 12px 12px 10px 12px;
  background-color: var(--el-bg-color);
  border-bottom: 1px solid var(--el-border-color-lighter);
  box-sizing: border-box;
  z-index: 10;
}
.brand-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.brand-title {
  color: #2c3e50;
  white-space: nowrap;
}
html.dark .brand-title {
  color: #cbd5e1;
}
.aside-content {
  flex: 1;
  overflow-y: auto;
  overflow-x: hidden;
  padding: 12px;
  box-sizing: border-box;
}
.sidebar-viewport {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
  overflow: hidden;
  transition: opacity 160ms ease;
}
.sidebar-viewport > * {
  width: calc(var(--expanded-width) - 1px);
}
.is-collapsed .sidebar-viewport {
  opacity: 0;
}
.lab-aside :deep(.el-card__header) {
  padding: 6px 12px !important;
}
.theme-trigger {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  cursor: pointer;
  color: #909399;
  padding: 2px;
}
.model-group {
  display: flex;
  flex-direction: column;
  gap: 10px;
  width: 100%;
}
.model-radio {
  margin-right: 0 !important;
  width: 100%;
  box-sizing: border-box;
}
.setting-label {
  font-size: 13px;
  font-weight: 500;
  color: #606266;
  margin-bottom: 6px;
  text-align: left;
}
.aside-toggle-bar {
  position: absolute;
  z-index: 2000;
  top: 50%;
  transform: translateY(-50%);
  right: -10px;
  opacity: 0;
  transition: all 0.25s cubic-bezier(0.4, 0, 0.2, 1);
}
.aside-toggle-bar .collapse-btn {
  width: 18px;
  height: 38px;
  padding: 0;
  min-height: auto;
  border-radius: 4px;
  background-color: var(--el-bg-color);
  border: 1px solid var(--el-border-color);
  box-shadow: 2px 0 6px rgba(0, 0, 0, 0.05);
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--el-text-color-secondary);
}
.lab-aside:hover .aside-toggle-bar,
.lab-aside:focus-within .aside-toggle-bar,
.lab-aside.is-collapsed .aside-toggle-bar {
  opacity: 1;
}
.collapse-btn:hover {
  background-color: var(--el-fill-color-light) !important;
  color: var(--el-color-primary) !important;
  box-shadow: 2px 0 8px rgba(0, 0, 0, 0.1);
}
.lab-aside.is-collapsed .aside-toggle-bar {
  right: 50%;
  transform: translate(50%, -50%);
}
.lab-aside.is-collapsed .collapse-btn {
  width: 28px;
  height: 28px;
  border-radius: 4px;
}
@media (prefers-reduced-motion: reduce) {
  .lab-aside, .sidebar-viewport, .aside-toggle-bar { transition: none; }
}
.lab-aside::-webkit-scrollbar,
.aside-content::-webkit-scrollbar {
  width: 5px;
  height: 5px;
  background: transparent;
}
.lab-aside::-webkit-scrollbar-thumb,
.aside-content::-webkit-scrollbar-thumb {
  background: rgba(0, 0, 0, 0.08);
  border-radius: 10px;
  transition: background 0.3s ease;
}
.lab-aside:hover::-webkit-scrollbar-thumb,
.aside-content:hover::-webkit-scrollbar-thumb {
  background: rgba(0, 0, 0, 0.2);
}
html.light .lab-aside { background-color: #ffffff; border-right: 1px solid #e4e7ed; }
html.dark .lab-aside::-webkit-scrollbar-thumb { background: rgba(255, 255, 255, 0.08); }
html.dark .lab-aside:hover::-webkit-scrollbar-thumb { background: rgba(255, 255, 255, 0.25); }
html.dark .aside-content::-webkit-scrollbar-thumb { background: rgba(255, 255, 255, 0.06); }
html.dark .aside-content:hover::-webkit-scrollbar-thumb { background: rgba(255, 255, 255, 0.2); }
</style>
