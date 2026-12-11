<template>

  <el-dialog
    title="Agent Providers"
    :model-value="showModelSettings"
    @update:model-value="$emit('update:showModelSettings', $event)"
    width="520px"
  >
    <template #header>
      <div class="provider-header">
        <LabIcon name="Server" :size="18" />
        <span class="el-dialog__title">Agent Providers</span>
        <p>Choose a model in the Lab Agent header to use it for chat.</p>
      </div>
    </template>
    <ProviderFields :providers="providers" @add="$emit('add-provider')" @remove="$emit('remove-provider', $event)" />
    <template #footer>
      <el-button size="small" @click="$emit('update:showModelSettings', false)">Cancel</el-button>
      <el-button size="small" type="primary" @click="$emit('save-providers')">Save & Apply</el-button>
    </template>
  </el-dialog>

  <!-- VLM provider dialog (Lab OS-owned; separate from the chat providers) -->
  <el-dialog
    title="VLM Providers"
    :model-value="showVlmProviderSettings"
    :show-close="!vlmSaving"
    :close-on-click-modal="!vlmSaving"
    :close-on-press-escape="!vlmSaving"
    @update:model-value="$emit('update:showVlmProviderSettings', $event)"
    width="520px"
  >
    <template #header>
      <div class="provider-header">
        <LabIcon name="Server" :size="18" />
        <span class="el-dialog__title">VLM Providers</span>
        <p>Choose a model under VLM Model to read temperatures from camera images.</p>
      </div>
    </template>
    <ProviderFields class="vlm-provider-list" :disabled="vlmSaving" :providers="vlmProviders" @add="$emit('add-vlm-provider')" @remove="$emit('remove-vlm-provider', $event)" />
    <template #footer>
      <el-button size="small" :disabled="vlmSaving" @click="$emit('update:showVlmProviderSettings', false)">Cancel</el-button>
      <el-button size="small" type="primary" :loading="vlmSaving" @click="$emit('save-vlm-provider')">Save & Apply</el-button>
    </template>
  </el-dialog>

  <!-- Email settings: recipients + sending credentials (Lab OS-owned config) -->
  <el-dialog
    title="Email Settings"
    :model-value="showEmailSettings"
    @update:model-value="$emit('update:showEmailSettings', $event)"
    width="520px"
  >
    <template #header>
      <div class="provider-header">
        <LabIcon name="Server" :size="18" />
        <span class="el-dialog__title">Email Settings</span>
        <p>Choose who receives experiment data and configure how Lab OS sends it.</p>
      </div>
    </template>
    <el-tabs v-model="emailTab">
      <el-tab-pane label="Recipients" name="recipients">
        <el-form label-width="110px" size="small">
          <div v-for="(r, idx) in emailRecipients" :key="idx" style="margin-bottom: 14px; border-bottom: 1px solid var(--el-border-color-lighter); padding-bottom: 10px;">
            <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px;">
              <span style="font-weight: bold; color: var(--el-color-primary);">Recipient {{ idx + 1 }}</span>
              <el-button size="small" type="danger" text @click="$emit('remove-email-recipient', idx)">Delete</el-button>
            </div>
            <el-form-item label="Name">
              <el-input :model-value="r.name"
                @update:model-value="(value: any) => renameEmailRecipient(idx, value)"
                placeholder="e.g. Alice" />
            </el-form-item>
            <el-form-item label="Recipient">
              <el-input v-model="r.email" placeholder="alice@example.com" />
            </el-form-item>
          </div>
          <el-button size="small" @click="$emit('add-email-recipient')" style="width: 100%;">+ Add Recipient</el-button>
        </el-form>
      </el-tab-pane>

      <el-tab-pane label="Sending" name="sending">
        <el-form label-width="110px" size="small">
          <el-form-item label="Provider">
            <el-radio-group v-model="emailSettings.provider">
              <el-radio-button value="resend">Resend</el-radio-button>
              <el-radio-button value="smtp">SMTP</el-radio-button>
              <el-radio-button value="webhook">Webhook</el-radio-button>
            </el-radio-group>
          </el-form-item>

          <template v-if="emailSettings.provider === 'resend'">
            <el-form-item label="From">
              <el-input v-model="emailSettings.resend.from" placeholder="onboarding@resend.dev" />
            </el-form-item>
            <el-form-item label="API key">
              <el-input v-model="emailSettings.resend.apiKey" type="password" autocomplete="new-password"
                :placeholder="emailSettings.resend.apiKeyConfigured ? 'Configured — leave blank to keep' : 're_...'" />
              <el-checkbox v-if="emailSettings.resend.apiKeyConfigured" v-model="emailSettings.resend.clearApiKey"
                style="margin-top: 4px;">Clear stored API key</el-checkbox>
            </el-form-item>
          </template>

          <template v-else-if="emailSettings.provider === 'smtp'">
            <el-form-item label="Host">
              <el-input v-model="emailSettings.smtp.host" placeholder="smtp.example.com" />
            </el-form-item>
            <el-form-item label="Port / TLS">
              <div style="display: flex; gap: 8px; align-items: center; width: 100%;">
                <el-input v-model.number="emailSettings.smtp.port" type="number" style="width: 110px;" />
                <el-checkbox v-model="emailSettings.smtp.secure">SSL/TLS</el-checkbox>
              </div>
              <div style="font-size: 12px; color: var(--el-text-color-secondary); line-height: 1.4; margin-top: 4px;">On for port 465. Off for 587: STARTTLS is used when the server offers it.</div>
            </el-form-item>
            <el-form-item label="User">
              <el-input v-model="emailSettings.smtp.user" placeholder="sender@example.com (blank for a relay without login)" />
            </el-form-item>
            <el-form-item label="Password">
              <el-input v-model="emailSettings.smtp.pass" type="password" autocomplete="new-password"
                :placeholder="emailSettings.smtp.passwordConfigured ? 'Configured — leave blank to keep' : 'SMTP password'" />
              <el-checkbox v-if="emailSettings.smtp.passwordConfigured" v-model="emailSettings.smtp.clearPass"
                style="margin-top: 4px;">Clear stored password</el-checkbox>
            </el-form-item>
            <el-form-item label="From">
              <el-input v-model="emailSettings.smtp.from" placeholder="sender@example.com" />
            </el-form-item>
          </template>

          <template v-else>
            <el-form-item label="URL">
              <el-input v-model="emailSettings.webhook.url" placeholder="https://hooks.example.com/..." />
              <div style="font-size: 12px; color: var(--el-text-color-secondary); line-height: 1.4; margin-top: 4px;">POSTs JSON {title, body, to}. A URL with {title} / {body} / {token} is sent as GET instead. No attachments.</div>
            </el-form-item>
            <el-form-item label="Token">
              <el-input v-model="emailSettings.webhook.token" type="password" autocomplete="new-password"
                :placeholder="emailSettings.webhook.tokenConfigured ? 'Configured — leave blank to keep' : 'Sent as Authorization: Bearer (optional)'" />
              <el-checkbox v-if="emailSettings.webhook.tokenConfigured" v-model="emailSettings.webhook.clearToken"
                style="margin-top: 4px;">Clear stored token</el-checkbox>
            </el-form-item>
          </template>

          <el-form-item label="Status">
            <el-tag :type="emailSettings.configured ? 'success' : 'warning'" size="small">
              {{ emailSettings.configured ? 'Configured' : 'Incomplete' }}
            </el-tag>
            <el-button size="small" style="margin-left: 10px;"
              :disabled="!emailSettings.configured"
              @click="$emit('test-email-settings')">Send test email</el-button>
          </el-form-item>
        </el-form>
      </el-tab-pane>
    </el-tabs>
    <template #footer>
      <el-button size="small" @click="$emit('update:showEmailSettings', false)">Cancel</el-button>
      <el-button size="small" type="primary" @click="$emit('save-email-recipients')">Save & Apply</el-button>
    </template>
  </el-dialog>

  <!-- Camera advanced parameter configuration dialog -->
  <el-dialog
    :model-value="showCamSettings"
    @update:model-value="$emit('update:showCamSettings', $event)"
    width="640px"
  >
    <template #header>
      <span class="el-dialog__title icon-label"><LabIcon name="Camera" :size="18" />Camera Stream Configuration</span>
    </template>
    <el-form label-width="70px" size="small">
      <el-row :gutter="20">
        <el-col :span="12" style="border-right: 1px solid var(--el-border-color-lighter);">
          <div class="config-column-title">Camera Name</div>
          <el-form-item v-for="cam in cameraConfigs" :key="cam.id" :label="cameraLabel(cam.id)" style="margin-bottom: 15px;">
            <el-input v-model="cam.name" />
          </el-form-item>
        </el-col>
        <el-col :span="12">
          <div class="config-column-title">Unit</div>
          <el-form-item v-for="cam in cameraConfigs" :key="cam.id" :label="cameraLabel(cam.id)" style="margin-bottom: 15px;">
            <el-input v-model="cam.unit" placeholder="e.g. °C" />
          </el-form-item>
        </el-col>
      </el-row>
    </el-form>
    <template #footer>
      <el-button size="small" type="primary" @click="$emit('save-cam-settings')">Save & Apply</el-button>
    </template>
  </el-dialog>

  <!-- Two-column compact custom dialog -->
  <el-dialog
    :model-value="showChartConfigDialog"
    @update:model-value="$emit('update:showChartConfigDialog', $event)"
    width="650px"
  >
    <template #header>
      <span class="el-dialog__title icon-label"><LabIcon name="ChartLine" :size="18" />Custom Chart Labels & Axes</span>
    </template>
    <el-form label-width="95px" size="small" label-position="left">
      <el-row :gutter="20">
        <!-- Left column: 6 data custom labels -->
        <el-col :span="12" style="border-right: 1px solid var(--el-border-color-lighter);">
          <div style="font-weight: bold; margin-bottom: 12px; color: var(--el-color-primary);">Data Labels</div>
          <template v-for="(label, idx) in chartConfig.data_labels" :key="idx">
            <el-form-item v-if="isDataIndexVisible(Number(idx) + 1)" :label="`Data Label ${Number(idx) + 1}`" style="margin-bottom: 15px;">
              <el-input v-model="chartConfig.data_labels[idx]" :placeholder="`Cam ${Number(idx) + 1}`" />
            </el-form-item>
          </template>
        </el-col>

        <!-- Right column: voltage/current, Y-axis custom labels and X-axis mode -->
        <el-col :span="12">
          <div style="font-weight: bold; margin-bottom: 12px; color: var(--el-color-primary);">X & Y Axes</div>

          <!-- Left Y-Axis -->
          <el-form-item label="Left Y-Axis" style="margin-bottom: 15px;">
            <el-input v-model="chartConfig.left_yaxis_label" placeholder="Temp (°C)" />
          </el-form-item>

          <!-- Right Y-Axis live preview -->
          <el-form-item label="Right Y-Axis" style="margin-bottom: 15px;">
            <el-input :model-value="`${chartConfig.voltage_label || 'Voltage (V)'} / ${chartConfig.current_label || 'Current (A)'}`" disabled />
          </el-form-item>

          <!-- Voltage -->
          <el-form-item label="Voltage" style="margin-bottom: 15px;">
            <el-input v-model="chartConfig.voltage_label" placeholder="Voltage (V)" />
          </el-form-item>

          <!-- Current -->
          <el-form-item label="Current" style="margin-bottom: 15px;">
            <el-input v-model="chartConfig.current_label" placeholder="Current (A)" />
          </el-form-item>

          <!-- X-Axis -->
          <el-form-item label="X-Axis" style="margin-bottom: 15px;">
            <el-input v-model="chartConfig.xaxis_label" placeholder="Time" />
          </el-form-item>

          <!-- Batch Mode (time axis mode) -->
          <el-form-item label="Batch Mode" style="margin-bottom: 15px;">
            <el-select v-model="chartConfig.elapsed_mode" style="width: 100%;">
              <el-option label="Continuous Batch Elapsed" value="continuous"></el-option>
              <el-option label="Independent Batch Elapsed" value="independent"></el-option>
            </el-select>
          </el-form-item>
        </el-col>
      </el-row>
    </el-form>
    <template #footer>
      <el-button size="small" @click="$emit('update:showChartConfigDialog', false)">Cancel</el-button>
      <el-button size="small" type="primary" @click="$emit('save-chart-config')">Save & Apply</el-button>
    </template>
  </el-dialog>

</template>

<script setup lang="ts">
import type { PropType } from 'vue'
import type { Row } from '../types/ui'
import { cameraLabel, isDataIndexVisible } from '../composables/cameraList'
import { ref } from 'vue'
import LabIcon from './LabIcon.vue'
import ProviderFields from './ProviderFields.vue'

const emailTab = ref('recipients')

function renameEmailRecipient(index: number, value: any) {
  const recipients = props.emailSettings?.recipients || []
  const recipient = recipients[index]
  if (!recipient) return
  const previous = recipient.name
  recipient.name = value
  const selected = props.emailSettings?.selectedRecipients
  if (previous && Array.isArray(selected)) {
    const position = selected.indexOf(previous)
    if (position >= 0) selected.splice(position, 1, value)
  }
}

const props = defineProps({
  showModelSettings: { type: Boolean, required: true },
  showVlmProviderSettings: { type: Boolean, required: true },
  vlmProviders: { type: Array as PropType<Row[]>, required: true },
  vlmSaving: Boolean,
  showEmailSettings: { type: Boolean, required: true },
  showCamSettings: { type: Boolean, required: true },
  showChartConfigDialog: { type: Boolean, required: true },
  providers: { type: Array as PropType<Row[]>, required: true },
  emailRecipients: { type: Array as PropType<Row[]>, required: true },
  emailSettings: {
    type: Object as PropType<Row>,
    default: () => ({
      provider: 'resend', defaultTo: '', recipients: [], selectedRecipients: [],
      resend: { from: '', apiKeyConfigured: false, apiKey: '', clearApiKey: false },
      smtp: { host: '', port: 465, secure: true, user: '', from: '', passwordConfigured: false, pass: '', clearPass: false },
      webhook: { url: '', tokenConfigured: false, token: '', clearToken: false },
      configured: false,
    }),
  },
  cameraConfigs: { type: Array as PropType<Row[]>, required: true },
  chartConfig: { type: Object as PropType<Row>, required: true }
})

defineEmits([
  'update:showModelSettings',
  'update:showVlmProviderSettings',
  'save-vlm-provider',
  'add-vlm-provider',
  'remove-vlm-provider',
  'update:showEmailSettings',
  'update:showCamSettings',
  'update:showChartConfigDialog',
  'save-providers',
  'add-provider',
  'remove-provider',
  'save-email-recipients',
  'test-email-settings',
  'add-email-recipient',
  'remove-email-recipient',
  'save-chart-config',
  'save-cam-settings'
])
</script>

<style scoped>
.provider-header {
  display: grid;
  grid-template-columns: 18px 1fr;
  align-items: center;
  gap: 4px 8px;
}
.provider-header p {
  grid-column: 2;
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--el-text-color-secondary);
}

.vlm-provider-list { max-height: 55vh; overflow-y: auto; padding-right: 4px; }

.icon-label {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.config-column-title {
  font-weight: bold;
  margin-bottom: 12px;
  color: var(--el-color-primary);
}
</style>
