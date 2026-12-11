<template>
  <div v-if="detail" :key="detail.run_id" class="run-detail">
    <div class="detail-title-row">
      <div>
        <div class="detail-title">{{ detail.plan?.name || detail.name || detail.run_id }}</div>
        <div class="detail-subtitle">{{ detailSubtitle }}</div>
      </div>
      <span class="run-status" :class="'status-' + detail.status">{{ statusLabel(detail.status) }}</span>
    </div>

    <slot name="after-title" />

    <section v-if="isTask" class="detail-card">
      <div class="card-title">Runs ({{ detail.attempts.length }})</div>
      <button
        v-for="attempt in detail.attempts"
        :key="attempt.run_id"
        type="button"
        class="child-link attempt-row"
        @click="selectRun(attempt.run_id)"
      >
        <span>{{ attempt.name }}</span>
        <span>
          {{ statusLabel(attempt.status) }}<template v-if="attempt.conclusion != null"> · {{ conclusionLabel(attempt.conclusion) }}</template>
          <template v-if="attempt.resultText"> · {{ attempt.resultText }}</template>
        </span>
        <span class="attempt-diff">Δ {{ attempt.diff }}</span>
        <span v-if="attempt.reasonText" class="attempt-reason">{{ attempt.reasonText }}</span>
      </button>
    </section>

    <template v-else-if="isCampaign">
      <section class="detail-card">
        <div class="campaign-actions">
          <button
            v-if="campaign?.status === 'draft'"
            type="button" class="action-btn" :disabled="!!actionLoading"
            @click="runCampaignAction('approve')"
          >Approve</button>
          <button
            v-if="campaign?.status === 'approved'"
            type="button" class="action-btn primary" :disabled="!!actionLoading"
            @click="runCampaignAction('start')"
          >Start</button>
        </div>
        <dl class="detail-facts">
          <div v-for="item in campaignFacts" :key="item.key">
            <dt>{{ item.key }}</dt><dd>{{ item.value }}</dd>
          </div>
        </dl>
      </section>

      <details v-if="campaignCandidates.length" class="detail-card section-details">
        <summary class="card-title">Candidates ({{ campaignCandidates.length }})</summary>
        <table class="candidate-table">
          <thead>
            <tr><th>ID</th><th>Status</th><th>Parameters</th><th>Result</th><th>Run</th></tr>
          </thead>
          <tbody>
            <tr v-for="candidate in campaignCandidates" :key="candidate.candidate_id">
              <td><code>{{ candidate.candidate_id }}</code></td>
              <td>{{ statusLabel(candidate.status) }}</td>
              <td><code class="params">{{ formatParameters(candidate.parameters) }}</code></td>
              <td>
                <span v-if="candidate.observation?.failure_class" class="evidence bad">{{ candidate.observation.failure_class }}</span>
                <span v-else-if="candidate.observation?.valid" class="evidence good">valid</span>
                <span v-if="candidateMetric(candidate, 'final_temp_c') != null" class="candidate-metric">final {{ candidateMetric(candidate, 'final_temp_c') }} °C</span>
              </td>
              <td>
                <button v-if="candidate.run_id" type="button" class="run-link" @click="selectRun(candidate.run_id)">{{ candidate.run_id }}</button>
                <span v-else>—</span>
              </td>
            </tr>
          </tbody>
        </table>
      </details>

      <details v-if="campaignReport" class="detail-card section-details">
        <summary class="card-title">Report &amp; audit</summary>
        <p class="audit-line">
          Audit
          <strong :class="campaignReport.audit?.passed ? 'good' : 'bad'">{{ campaignReport.audit?.passed ? 'passed' : 'issues' }}</strong>
        </p>
        <ul v-if="campaignReport.audit?.issues?.length" class="detail-list">
          <li v-for="issue in campaignReport.audit.issues" :key="issue">{{ issue }}</li>
        </ul>
        <div v-if="campaignReport.skipped?.length" class="detail-list">
          <div v-for="item in campaignReport.skipped" :key="item.candidate_id">{{ item.candidate_id }} · {{ item.reason || 'infeasible' }}</div>
        </div>
        <button type="button" class="action-btn" :disabled="bundleLoading" @click="downloadBundle">
          {{ bundleLoading ? 'Preparing…' : 'Download bundle' }}
        </button>
      </details>

      <details v-if="campaign" class="detail-card section-details">
        <summary class="card-title">Technical details</summary>
        <dl class="detail-facts">
          <div v-for="item in technicalFacts" :key="item.key">
            <dt>{{ item.key }}</dt><dd>{{ item.value }}</dd>
          </div>
        </dl>
        <details class="nested-details">
          <summary>Manifest</summary>
          <dl class="detail-facts">
            <div><dt>Objective</dt><dd>{{ campaign.manifest?.objective?.metric || '—' }}</dd></div>
            <div><dt>Template</dt><dd>{{ campaign.manifest?.template?.kind || '—' }}</dd></div>
            <div><dt>Budget</dt><dd>{{ campaign.manifest?.budget?.max_runs ?? '—' }} runs</dd></div>
            <div v-if="campaign.manifest?.autonomy?.agent_wait_timeout_sec != null"><dt>Agent wait limit</dt><dd>{{ campaign.manifest.autonomy.agent_wait_timeout_sec }} s</dd></div>
          </dl>
        </details>
      </details>
    </template>

    <template v-else>
      <section class="detail-card result-card" :class="'result-' + resultTone">
        <div class="result-line">
          <span class="result-answer">{{ resultAnswer }}</span>
          <span v-if="resultDetail" class="result-reason">{{ resultDetail }}</span>
        </div>
        <dl v-if="resultFacts.length" class="detail-facts">
          <div v-for="item in resultFacts" :key="item.key">
            <dt>{{ item.key }}</dt><dd>{{ item.value }}</dd>
          </div>
        </dl>
        <dl v-if="recordedValues.length" class="detail-facts recorded">
          <div v-for="item in recordedValues" :key="item.key">
            <dt>{{ item.key }}</dt><dd>{{ item.value }}</dd>
          </div>
        </dl>
        <table v-if="roundFacts.length" class="round-table">
          <thead>
            <tr><th>Round</th><th>Start</th><th>Peak</th><th>Heat</th><th>Heat target</th><th>End</th></tr>
          </thead>
          <tbody>
            <tr v-for="item in roundFacts" :key="item.round">
              <td>{{ item.round }}</td>
              <td>{{ number(item.start_temp_c, '°C') }}</td>
              <td>{{ number(item.peak_temp_c, '°C') }}<span v-if="item.peak_at_sec != null" class="muted"> @ {{ duration(item.peak_at_sec) }}</span></td>
              <td>{{ duration(item.heat_sec) }}<span v-if="item.mean_heat_power_w != null" class="muted"> · {{ number(item.mean_heat_power_w, 'W') }}</span></td>
              <td>
                <template v-if="item.heat_target_c == null">—</template>
                <template v-else-if="item.heat_target_reached_at_sec != null">{{ number(item.heat_target_c, '°C') }} at {{ duration(item.heat_target_reached_at_sec) }}</template>
                <span v-else class="not-reached">{{ number(item.heat_target_c, '°C') }} not reached</span>
              </td>
              <td>{{ number(item.end_temp_c, '°C') }}</td>
            </tr>
          </tbody>
        </table>
      </section>

      <section class="detail-card">
        <div class="card-title">
          Temperature<template v-if="chartSelectable && measurements?.batch_id"> · {{ measurements.batch_id }}</template>
        </div>
        <svg
          v-if="chart"
          class="temp-chart"
          :viewBox="`0 0 ${CHART.w} ${CHART.h}`"
          role="img"
          :aria-label="`Temperature from ${chart.yMin} to ${chart.yMax} °C over ${duration(chart.xMax)}`"
        >
          <line
            v-for="tick in chart.yTicks" :key="'g' + tick.value"
            class="grid" :x1="CHART.left" :x2="CHART.w - CHART.right" :y1="tick.y" :y2="tick.y"
          />
          <text
            v-for="tick in chart.yTicks" :key="'l' + tick.value"
            class="axis-label" :x="CHART.left - 6" :y="tick.y + 3" text-anchor="end"
          >{{ tick.value }} °C</text>
          <text class="axis-label" :x="CHART.left" :y="CHART.h - 2">0</text>
          <text class="axis-label" :x="CHART.w - CHART.right" :y="CHART.h - 2" text-anchor="end">{{ duration(chart.xMax) }}</text>
          <template v-if="chart.targetY != null">
            <line class="target" :x1="CHART.left" :x2="CHART.w - CHART.right" :y1="chart.targetY" :y2="chart.targetY" />
            <text class="target-label" :x="CHART.w - CHART.right - 2" :y="chart.targetY - 4" text-anchor="end">target {{ chart.target }} °C</text>
          </template>
          <polyline class="series" :points="chart.points" />
        </svg>
        <p v-else-if="measurementLoading" class="run-note">Loading measurements…</p>
        <p v-else class="run-note">No samples are available for this measurement yet.</p>
      </section>

      <details class="detail-card section-details">
        <summary class="card-title">More details</summary>

        <div class="detail-group">
          <div class="block-label">Settings</div>
          <dl class="detail-facts">
            <div><dt>Method</dt><dd>{{ methodLabel(detailKind) }}</dd></div>
            <div v-for="item in settingFacts" :key="item.key">
              <dt>{{ item.key }}</dt><dd>{{ item.value }}</dd>
            </div>
          </dl>
          <ol v-if="steps.length" class="detail-list">
            <li v-for="(step, index) in steps" :key="index">{{ step.title || step.type }}</li>
          </ol>
          <ol v-if="rounds.length" class="detail-list">
            <li v-for="(round, index) in rounds" :key="index">{{ roundLabel(round) }}</li>
          </ol>
        </div>

        <div v-if="executionRecords.length" class="detail-group">
          <div class="block-label">Data</div>
          <p v-if="chartSelectable" class="run-note">Select a batch to show it in the chart.</p>
          <div
            v-for="record in executionRecords"
            :key="record.run_id"
            class="execution-row"
            :class="{ active: chartSelectable && record.run_id === measurements?.batch_id }"
          >
            <button
              v-if="chartSelectable"
              type="button"
              class="batch-pick"
              @click="loadMeasurements(record.run_id)"
            >
              <span class="batch-id">{{ record.run_id }}</span>
              <span class="batch-meta">{{ recordMeta(record) }}</span>
            </button>
            <div v-else class="batch-pick static">
              <span class="batch-id">{{ record.run_id }}</span>
              <span class="batch-meta">{{ recordMeta(record) }}</span>
            </div>
            <button
              v-if="record.loaded"
              type="button" class="link-btn" @click="selectRun(record.run_id)"
            >Open run</button>
            <button type="button" class="link-btn" @click="downloadExecutionSamples(record.run_id)">
              Download CSV
            </button>
          </div>
        </div>

        <div class="detail-group">
          <div class="block-label">Record</div>
          <dl class="detail-facts">
            <div v-for="item in technicalFacts" :key="item.key">
              <dt>{{ item.key }}</dt>
              <dd>
                <button
                  v-if="item.key === 'Parent run'"
                  type="button" class="run-link" @click="selectRun(item.value)"
                >{{ item.value }}</button>
                <template v-else>{{ item.value }}</template>
              </dd>
            </div>
          </dl>
        </div>

        <details v-if="detail.plan?.source" class="nested-details">
          <summary>Protocol source</summary>
          <pre class="protocol-source">{{ detail.plan.source }}</pre>
        </details>
        <button type="button" class="link-btn record-download" @click="downloadRecord">Download full record (JSON)</button>
      </details>
    </template>
  </div>
</template>

<script setup lang="ts">
import type { PropType } from 'vue'
import type { Row } from '../types/ui'
import { computed, ref, watch } from 'vue'
import { formatLocalTime } from '../utils/time'
import {
  downloadExperimentRunSamples, getBatchMeasurements, getExperimentRun,
} from '../api/experimentRuns'
import {
  campaignAction, getCampaign, getCampaignBundle, getCampaignReport,
} from '../api/campaigns'

// The detail of one Activity entry: a run, a campaign, or a repeated
// experiment (runs sharing a task id). The parent owns the list and polling.
const props = defineProps({
  entry: { type: Object as PropType<Row>, default: null },
  runs: { type: Array as PropType<Row[]>, default: () => [] },
})
const emit = defineEmits(['select-run', 'changed', 'error'])

const detail = ref<Row | null>(null)
const campaignDetail = ref<Row | null>(null)
const campaignReport = ref<Row | null>(null)
const bundleLoading = ref(false)
const measurements = ref<Row | null>(null)
const measurementLoading = ref(false)
const selectedBatchId = ref('')
let measurementRevision = 0
let detailRevision = 0
const actionLoading = ref('')
const error = ref('')

const steps = computed(() => detail.value?.plan?.spec?.steps || [])
const observations = computed(() => detail.value?.observations || [])
const isCampaign = computed(() => detail.value?.kind === 'campaign')
const isTask = computed(() => detail.value?.synthetic === true && detail.value?.kind === 'task')
const campaign = computed(() => (isCampaign.value ? campaignDetail.value : null))
const campaignCandidates = computed(() => (campaign.value?.candidates || []).slice(-12).reverse())
const executionRecords = computed(() => {
  if (!detail.value) return []
  const rows = []
  const seen = new Set()
  for (const run of props.runs) {
    if (run.parent_run_id === detail.value.run_id && run.role === 'execution') {
      rows.push({ run_id: run.run_id, kind: run.kind, status: run.status, loaded: true })
      seen.add(run.run_id)
    }
  }
  for (const link of detail.value.linked_runs || []) {
    if (!link?.run_id || seen.has(link.run_id)) continue
    rows.push({ run_id: link.run_id, kind: link.kind || 'target', status: '', loaded: false })
    seen.add(link.run_id)
  }
  return rows
})
const rounds = computed(() => detail.value?.plan?.rounds || [])
const targetPlan = computed(() => {
  const plan = detail.value?.plan
  if (!plan || (!plan.target_c && !plan.ramp_sec)) return null
  return plan
})

const KIND_LABELS: Record<string, string> = {
  spec: 'Multi-step recipe', target: 'Target control', target_control: 'Target control',
  autonomous_loop: 'Multi-round loop', steady_state: 'Steady-state recipe',
  protocol: 'Python protocol', campaign: 'Campaign', task: 'Repeated experiment',
}
const campaignFacts = computed(() => {
  const c = campaign.value
  if (!c) return []
  const budget = c.manifest?.budget || {}
  const counters = c.counters || {}
  const best = c.best
  const objective = c.manifest?.objective || {}
  const objectiveLabel = objective.target_value != null
    ? `${objective.metric} → ${objective.target_value}`
    : (objective.metric || '—')
  const bestValue = best?.metric_value != null && best?.target_value != null
    ? `${best.metric_value} (target ${best.target_value})`
    : best?.value
  return [
    { key: 'Objective', value: objectiveLabel },
    { key: 'Budget', value: `${budget.used_runs ?? counters.runs_started ?? 0} / ${budget.max_runs ?? '—'} runs` },
    { key: 'Candidates', value: String((c.candidates || []).length) },
    {
      key: 'Best',
      value: bestValue != null
        ? `${bestValue}${best.candidate_id ? ' · ' + best.candidate_id : ''}`
        : '—',
    },
  ]
})
const statusLabel = (value: any) => String(value || '').replace(/_/g, ' ').replace(/^./, c => c.toUpperCase())
const conclusionLabel = (value: any) => {
  if (value === true) return 'Goal met'
  if (value === false) return 'Goal not met'
  if (value && typeof value === 'object') {
    const action = String(value.action || '').toLowerCase()
    if (action === 'accept') return 'Goal met'
    if (action === 'reject') return 'Goal not met'
    if (action === 'inconclusive') return 'Unable to determine'
    return value.action ? `Decision: ${value.action}` : 'Decision recorded'
  }
  if (typeof value === 'string' && value) {
    const action = value.toLowerCase()
    if (action === 'accept') return 'Goal met'
    if (action === 'reject') return 'Goal not met'
    if (action === 'inconclusive') return 'Unable to determine'
    return value
  }
  return 'Conclusion not recorded'
}
const KIND_HELP: Record<string, string> = {
  campaign: 'A campaign schedules candidate experiments and tracks the best result within a budget.',
  protocol: 'One experiment written as a Python protocol.',
  spec: 'One fixed multi-step recipe experiment.',
  target: 'One closed-loop target-temperature run.',
  target_control: 'One closed-loop target-temperature run.',
  autonomous_loop: 'One multi-round heat and cool loop.',
  steady_state: 'One steady-state hold recipe.',
}
const methodLabel = (value: any) => KIND_LABELS[value] || value || 'Run'
const kindHelp = (value: any) => KIND_HELP[value] || ''
const number = (value: any, unit: string) => value == null || !Number.isFinite(Number(value))
  ? '—' : `${Number(Number(value).toFixed(2))} ${unit}`
// One time format everywhere: "45s", "1m 02s".
const duration = (value: any) => {
  if (value == null || !Number.isFinite(Number(value))) return '—'
  const seconds = Math.max(0, Math.round(Number(value)))
  const minutes = Math.floor(seconds / 60)
  return minutes ? `${minutes}m ${String(seconds % 60).padStart(2, '0')}s` : `${seconds}s`
}
const roundLabel = (round: Row) => {
  const heat = round?.heat
    ? `${round.heat.mode} ${round.heat.target ?? round.heat.duration_sec}`
    : 'no heat'
  const cool = round?.cool
    ? `${round.cool.mode} ${round.cool.target ?? round.cool.duration_sec}`
    : 'no cool'
  return `${round?.cam || 'cam'} · heat ${heat} · cool ${cool}`
}
const formatParameters = (parameters: Row) => {
  const entries = Object.entries(parameters || {})
  if (!entries.length) return '—'
  return entries.map(([key, value]) =>
    `${key}=${typeof value === 'number' ? Number(value.toFixed(3)) : value}`).join(' · ')
}
const candidateMetric = (candidate: Row, key: string) => candidate?.observation?.metrics?.[key]
const observedMetrics = computed(() => {
  const observed = detail.value?.science?.observed
  return observed && typeof observed === 'object' ? observed : {}
})
const measuredTemp = computed(() => {
  const metrics = observedMetrics.value
  const value = metrics.hold_end_temp_c ?? metrics.final_temp_c
  return value == null ? null : Number(value)
})
const runDurationSec = computed(() => {
  const item = detail.value
  if (!item?.created_at || !item?.updated_at) return null
  const seconds = (Date.parse(item.updated_at) - Date.parse(item.created_at)) / 1000
  return Number.isFinite(seconds) && seconds >= 0 ? seconds : null
})
const isRunning = computed(() => detail.value?.status === 'running')
// Spec runs do not store a kind in their record; infer it from the plan shape.
const detailKind = computed(() => {
  const item = detail.value
  if (!item) return ''
  const plan = item.plan || {}
  if (item.kind && item.kind !== 'task') return item.kind
  if (plan.kind) return plan.kind
  if (plan.spec || plan.steps?.length) return 'spec'
  if (plan.rounds?.length) return 'autonomous_loop'
  if (plan.baseline_sec != null && plan.expected_resistance_ohm) return 'steady_state'
  if (plan.target_c != null || plan.ramp_sec != null) return 'target_control'
  return ''
})
const detailSubtitle = computed(() => {
  const item = detail.value
  if (!item) return ''
  if (isTask.value) return `${item.attempts.length} runs for one request`
  if (isCampaign.value) {
    return ['Campaign', item.created_at ? formatLocalTime(item.created_at) : ''].filter(Boolean).join(' · ')
  }
  return [methodLabel(detailKind.value), item.created_at ? formatLocalTime(item.created_at) : '']
    .filter(Boolean).join(' · ')
})
const conclusionTone = (value: any) => {
  if (value === true) return 'accept'
  if (value === false) return 'reject'
  const action = value && typeof value === 'object'
    ? String(value.action || '').toLowerCase()
    : (typeof value === 'string' ? value.toLowerCase() : '')
  if (action === 'accept' || action === 'reject' || action === 'inconclusive') return action
  return 'neutral'
}
// Built-in recipes record facts only, so the headline is the run status. A
// protocol that called lab.decide itself still shows its decision.
const STATUS_ANSWERS: Record<string, string> = {
  succeeded: 'Finished', completed: 'Finished', failed: 'Failed', interrupted: 'Interrupted',
  cancelled: 'Stopped', stopped: 'Stopped', incomplete: 'Incomplete',
  awaiting_approval: 'Awaiting approval', queued: 'Queued', paused: 'Paused',
}
const hasDecision = computed(() => detail.value?.conclusion != null)
const resultAnswer = computed(() => {
  if (isRunning.value) return 'Running'
  if (hasDecision.value) return conclusionLabel(detail.value?.conclusion)
  return STATUS_ANSWERS[detail.value?.status] || statusLabel(detail.value?.status) || 'Recorded'
})
const resultTone = computed(() => {
  if (hasDecision.value) return conclusionTone(detail.value?.conclusion)
  if (['failed', 'interrupted'].includes(detail.value?.status)) return 'reject'
  return 'neutral'
})
const resultDetail = computed(() => {
  const item = detail.value
  if (!item) return ''
  const latest = item.latest
  if (isRunning.value && latest) {
    return [number(latest.temp_c, '°C'), duration(latest.elapsed_sec)].filter(value => value !== '—').join(' · ')
  }
  return item.reason || ''
})
// Per-round facts a loop recorded (services/loop_facts.py), if any.
const roundFacts = computed(() => {
  const rounds = detail.value?.science?.observed?.rounds
  return Array.isArray(rounds) ? rounds.filter(item => item && typeof item === 'object') : []
})
// The measured facts a recipe recorded, in reading order. Missing ones are skipped.
const resultFacts = computed(() => {
  const m = observedMetrics.value
  const rows = []
  const has = (key: string) => m[key] != null && Number.isFinite(Number(m[key]))
  if (has('target_c')) rows.push({ key: 'Target', value: number(m.target_c, '°C') })
  if (has('reached_at_sec')) rows.push({ key: 'Reached at', value: duration(m.reached_at_sec) })
  if (has('peak_temp_c')) {
    rows.push({ key: 'Peak', value: number(m.peak_temp_c, '°C') + (has('peak_at_sec') ? ` @ ${duration(m.peak_at_sec)}` : '') })
  }
  if (has('overshoot_c')) rows.push({ key: 'Overshoot', value: number(m.overshoot_c, '°C') })
  if (has('hold_min_temp_c') && has('hold_max_temp_c')) {
    rows.push({ key: 'Hold range', value: `${number(m.hold_min_temp_c, '')}–${number(m.hold_max_temp_c, '°C')}`.replace(' –', '–') })
  }
  if (measuredTemp.value != null) rows.push({ key: 'Measured', value: number(measuredTemp.value, '°C') })
  if (has('hold_mean_deviation_c')) rows.push({ key: 'Hold deviation', value: number(m.hold_mean_deviation_c, '°C') })
  if (has('peak_power_w')) rows.push({ key: 'Peak power', value: number(m.peak_power_w, 'W') })
  const uncertainty = detail.value?.science?.uncertainty
  if (uncertainty != null && Number.isFinite(Number(uncertainty))) {
    rows.push({ key: 'Uncertainty', value: `± ${number(uncertainty, '°C')}` })
  }
  if (runDurationSec.value != null) rows.push({ key: 'Duration', value: duration(runDurationSec.value) })
  return rows
})
const technicalFacts = computed(() => {
  const item = detail.value
  if (!item) return []
  const plan = item.plan || {}
  const rows = [
    ['Run', item.run_id],
    ['Plan', plan.plan_id],
    ['Campaign', item.campaign_id || plan.campaign_id],
    ['Candidate', item.candidate_id || plan.candidate_id],
    ['Request', item.task_id],
    ['Parent run', item.parent_run_id],
    ['Created', item.created_at ? formatLocalTime(item.created_at) : ''],
    ['Updated', item.updated_at ? formatLocalTime(item.updated_at) : ''],
  ]
  return rows
    .filter(([, value]) => value != null && value !== '')
    .map(([key, value]) => ({ key, value: String(value) }))
})
// The temperature chart is drawn in fixed units with its aspect ratio kept,
// so the line has one width everywhere (a stretched SVG thins steep segments).
const CHART = { w: 600, h: 170, left: 46, right: 8, top: 10, bottom: 18 }
const chartTarget = computed(() => {
  const value = observedMetrics.value.target_c ?? detail.value?.plan?.target_c
  return value != null && Number.isFinite(Number(value)) ? Number(value) : null
})
const chart = computed(() => {
  const points = (measurements.value?.points || [])
    .filter((point: Row) => point[1] != null && Number.isFinite(Number(point[0])) && Number.isFinite(Number(point[1])))
  if (points.length < 2) return null
  const xs = points.map((point: Row) => Number(point[0]))
  const ys = points.map((point: Row) => Number(point[1]))
  const target = chartTarget.value
  const minX = Math.min(...xs); const maxX = Math.max(...xs)
  const low = Math.min(...ys, ...(target != null ? [target] : []))
  const high = Math.max(...ys, ...(target != null ? [target] : []))
  const yMin = Math.floor(low - 1); const yMax = Math.ceil(high + 1)
  const spanX = maxX - minX || 1
  const spanY = yMax - yMin || 1
  const plotW = CHART.w - CHART.left - CHART.right
  const plotH = CHART.h - CHART.top - CHART.bottom
  const px = (x: number) => CHART.left + (x - minX) / spanX * plotW
  const py = (y: number) => CHART.top + (yMax - y) / spanY * plotH
  const middle = Math.round((yMin + yMax) / 2)
  const tickValues = [...new Set([yMax, middle, yMin])]
  return {
    points: points.map(([x, y]: number[]) => `${px(Number(x)).toFixed(1)},${py(Number(y)).toFixed(1)}`).join(' '),
    yMin, yMax, xMax: maxX - minX,
    yTicks: tickValues.map(value => ({ value, y: Number(py(value).toFixed(1)) })),
    target: target != null ? Number(target.toFixed(1)) : null,
    targetY: target != null ? Number(py(target).toFixed(1)) : null,
  }
})
// A loop records one batch per round; only then is there a batch to choose.
const chartSelectable = computed(() => executionRecords.value.length > 1)
const recordMeta = (record: Row) => [
  methodLabel(record.kind),
  record.loaded ? statusLabel(record.status) : 'measurement batch',
].filter(Boolean).join(' · ')
// Settings the run was asked for, flattened into one list.
const settingFacts = computed(() => {
  const plan = targetPlan.value
  const rows = []
  if (plan) {
    if (plan.target_c != null) rows.push({ key: 'Target', value: number(plan.target_c, '°C') })
    if (plan.ramp_sec != null) rows.push({ key: 'Ramp', value: duration(plan.ramp_sec) })
    if (plan.hold_sec != null) rows.push({ key: 'Hold', value: duration(plan.hold_sec) })
    if (plan.cool_sec != null) rows.push({ key: 'Cool', value: duration(plan.cool_sec) })
    if (plan.max_power_w != null) rows.push({ key: 'Power cap', value: number(plan.max_power_w, 'W') })
    if (plan.cam_id) rows.push({ key: 'Camera', value: plan.cam_id })
  }
  const hypothesis = detail.value?.science?.hypothesis
  if (typeof hypothesis === 'string' && hypothesis.trim()) rows.push({ key: 'Hypothesis', value: hypothesis })
  if (steps.value.length) rows.push({ key: 'Steps', value: String(steps.value.length) })
  if (rounds.value.length) rows.push({ key: 'Rounds', value: String(rounds.value.length) })
  return rows
})
// Values a protocol recorded itself with lab.record (name, value, unit).
// Built-in calls also log their whole return value ("controlled_heat") and a
// copy of the science record ("science"): those are bookkeeping, not results,
// and stay in the JSON download.
const recordedValues = computed(() => observations.value
  .filter((item: Row) => item?.name && (typeof item.value === 'number' || typeof item.value === 'string'))
  .map((item: Row) => ({ key: item.name, value: formatObservation(item) })))
const formatObservation = (item: Row) => {
  const value = item?.value
  if (value && typeof value === 'object') return JSON.stringify(value)
  return item?.unit ? `${value} ${item.unit}` : String(value ?? '—')
}
async function refreshDetail(runId: string) {
  const revision = ++detailRevision
  const item = props.entry
  if (item?.kind === 'campaign') {
    if (revision !== detailRevision || props.entry?.run_id !== runId) return
    detail.value = item
    measurements.value = null
    await loadCampaign(runId)
    return
  }
  const { data } = await getExperimentRun(runId)
  if (revision !== detailRevision || props.entry?.run_id !== runId) return
  detail.value = data
  await loadMeasurements(selectedBatchId.value || undefined)
}

async function loadMeasurements(batchId?: string) {
  const runId = detail.value?.run_id
  if (!runId) return
  const revision = ++measurementRevision
  measurementLoading.value = true
  try {
    const { data } = await getBatchMeasurements(runId, batchId || undefined)
    if (revision !== measurementRevision) return
    measurements.value = data
    selectedBatchId.value = data?.batch_id || batchId || ''
  } catch (exc: any) {
    if (revision === measurementRevision) measurements.value = null
  } finally {
    if (revision === measurementRevision) measurementLoading.value = false
  }
}

async function loadCampaign(campaignId: string) {
  try {
    const { data } = await getCampaign(campaignId)
    campaignDetail.value = data
    campaignReport.value = null
    error.value = ''
  } catch (exc: any) {
    error.value = 'Could not load this campaign.'
    return
  }
  try {
    const { data } = await getCampaignReport(campaignId)
    campaignReport.value = data
  } catch (exc: any) {
    campaignReport.value = null
  }
}

async function downloadExecutionSamples(runId: string) {
  if (!detail.value?.run_id) return
  try {
    const { data } = await downloadExperimentRunSamples(detail.value.run_id, runId)
    const url = URL.createObjectURL(data)
    const link = document.createElement('a')
    link.href = url
    link.download = `${runId}-samples.csv`
    link.click()
    URL.revokeObjectURL(url)
  } catch (exc: any) {
    error.value = 'Could not download this batch.'
  }
}

// Everything the run stored (science, observations, outcome), as one file.
function downloadRecord() {
  const item = detail.value
  if (!item?.run_id) return
  const url = URL.createObjectURL(new Blob([JSON.stringify(item, null, 2)], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url
  link.download = `${item.run_id}.json`
  link.click()
  URL.revokeObjectURL(url)
}

async function downloadBundle() {
  const campaignId = detail.value?.run_id
  if (!campaignId) return
  bundleLoading.value = true
  try {
    const { data } = await getCampaignBundle(campaignId)
    const url = URL.createObjectURL(data)
    const link = document.createElement('a')
    link.href = url
    link.download = `${campaignId}-bundle.zip`
    link.click()
    URL.revokeObjectURL(url)
  } catch (exc: any) {
    error.value = 'Could not download the campaign bundle.'
  } finally {
    bundleLoading.value = false
  }
}

function selectRun(runId: string) {
  emit('select-run', runId)
}

function attemptParams(attemptDetail: Row | null) {
  if (!attemptDetail) return null
  const plan = attemptDetail.plan || {}
  const params: Row = {}
  ;(plan.spec?.steps || []).forEach((step: Row, index: number) => {
    const prefix = `step${index + 1}`
    if (step.type != null) params[`${prefix}.type`] = step.type
    if (step.target_c != null) params[`${prefix}.target_c`] = step.target_c
    if (step.power_w != null) params[`${prefix}.power_w`] = step.power_w
    if (step.duration_sec != null) params[`${prefix}.duration_sec`] = step.duration_sec
    if (step.until?.max_sec != null) params[`${prefix}.until.max_sec`] = step.until.max_sec
    if (step.until?.temp_below != null) params[`${prefix}.until.temp_below`] = step.until.temp_below
    if (step.until?.temp_at_least != null) params[`${prefix}.until.temp_at_least`] = step.until.temp_at_least
    if (step.until?.temp_stable != null) params[`${prefix}.until.temp_stable`] = step.until.temp_stable
  })
  for (const key of ['target_c', 'max_power_w', 'ramp_sec', 'hold_sec', 'cool_sec', 'cam_id']) {
    if (plan[key] != null && params[key] == null) params[key] = plan[key]
  }
  return Object.keys(params).length ? params : null
}

function parameterDiff(current: Row | null, previous: Row | null) {
  if (!current || !previous) return 'parameters not comparable'
  const keys = new Set([...Object.keys(current), ...Object.keys(previous)])
  const changes = []
  for (const key of keys) {
    const before = previous[key]
    const after = current[key]
    if (String(before) !== String(after)) {
      changes.push(`${key}: ${before ?? '—'} → ${after ?? '—'}`)
    }
  }
  return changes.length ? changes.join(' · ') : 'same parameters'
}

function attemptReason(attemptDetail: Row | null, fallback: any) {
  const notes = attemptDetail?.science?.notes
  if (notes) return `reason: ${notes}`
  const reason = attemptDetail?.reason || fallback?.reason
  if (reason && !['Protocol completed.', 'All approved steps completed.', 'Autonomous loop completed.'].includes(reason)) {
    return `reason: ${reason}`
  }
  return ''
}

function attemptResult(attemptDetail: Row | null) {
  const observed = attemptDetail?.science?.observed
  const metrics = observed && typeof observed === 'object' ? observed : {}
  const temp = metrics.hold_end_temp_c ?? metrics.final_temp_c
    ?? attemptDetail?.outcome?.metrics?.final_temp_c
  if (temp == null) return ''
  return `held at ${Number(temp).toFixed(2)} °C`
}

async function loadTask(item: Row) {
  measurementRevision++
  campaignDetail.value = null
  measurements.value = null
  selectedBatchId.value = ''
  const attempts = []
  let previousParams: Row | null = null
  let firstAttempt = true
  for (const child of item.children || []) {
    let attemptDetail = null
    try {
      const { data } = await getExperimentRun(child.run_id)
      attemptDetail = data
    } catch (exc: any) {
      attemptDetail = null
    }
    const params = attemptParams(attemptDetail)
    attempts.push({
      ...child,
      diff: firstAttempt ? 'first attempt' : parameterDiff(params, previousParams),
      reasonText: attemptReason(attemptDetail, child),
      resultText: attemptResult(attemptDetail),
    })
    previousParams = params
    firstAttempt = false
  }
  detail.value = {
    run_id: item.run_id,
    kind: 'task',
    synthetic: true,
    task_id: item.task_id,
    name: item.name,
    attempts,
  }
}

async function runCampaignAction(action: 'approve' | 'start' | 'pause' | 'resume' | 'stop') {
  const campaignId = detail.value?.run_id
  if (!campaignId) return
  actionLoading.value = action
  try {
    await campaignAction(campaignId, action)
    emit('changed')
    await loadCampaign(campaignId)
  } catch (exc: any) {
    error.value = `Could not ${action} this campaign.`
  } finally {
    actionLoading.value = ''
  }
}

async function load(entry: Row) {
  measurementRevision++
  selectedBatchId.value = ''
  campaignDetail.value = null
  campaignReport.value = null
  measurements.value = null
  if (!entry) {
    detail.value = null
    return
  }
  try {
    if (entry.synthetic) await loadTask(entry)
    else await refreshDetail(entry.run_id)
    error.value = ''
  } catch (exc: any) {
    error.value = 'Could not load this entry.'
  }
}

/** Re-read the selected entry (the parent calls this on its poll). */
async function refresh() {
  const entry = props.entry
  if (!entry || entry.synthetic) return
  try {
    await refreshDetail(entry.run_id)
  } catch (exc: any) {
    error.value = 'Could not load this entry.'
  }
}

watch(error, value => { if (value) emit('error', value) })
watch(() => props.entry?.run_id, () => { void load(props.entry) }, { immediate: true })

defineExpose({ refresh })
</script>

<style scoped>
.run-detail { display: flex; flex-direction: column; gap: 10px; }
.run-name { font-size: 12px; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.run-link, .child-link { border: 0; background: transparent; color: var(--el-color-primary); cursor: pointer; font: inherit; padding: 0; text-align: left; }
.child-link { display: flex; flex-direction: column; gap: 2px; padding: 4px 0; font-size: 12px; }
.child-link span:last-child { color: var(--el-text-color-secondary); font-size: 10px; }
.run-name { font-size: 12px; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.run-status { font-size: 10px; padding: 2px 6px; border-radius: 999px; background: var(--el-fill-color); color: var(--el-text-color-secondary); width: fit-content; }
.status-running { background: var(--el-color-primary-light-9); color: var(--el-color-primary); }
.status-succeeded { background: var(--el-color-success-light-9); color: var(--el-color-success); }
.status-incomplete { background: var(--el-color-warning-light-9); color: var(--el-color-warning); }
.status-failed, .status-interrupted { background: var(--el-color-danger-light-9); color: var(--el-color-danger); }
.status-cancelled { background: var(--el-fill-color); color: var(--el-text-color-secondary); }
.status-draft { background: var(--el-fill-color); color: var(--el-text-color-secondary); }
.status-awaiting_approval { background: var(--el-color-warning-light-9); color: var(--el-color-warning); }
.status-queued { background: var(--el-color-primary-light-9); color: var(--el-color-primary); }
.status-approved { background: var(--el-color-primary-light-9); color: var(--el-color-primary); }
.status-paused { background: var(--el-color-warning-light-9); color: var(--el-color-warning); }
.status-completed { background: var(--el-color-success-light-9); color: var(--el-color-success); }
.status-stopped { background: var(--el-fill-color); color: var(--el-text-color-secondary); }
.campaign-actions { display: flex; flex-wrap: wrap; gap: 6px; }
.campaign-actions + .detail-facts { margin-top: 8px; }
.action-btn { border: 1px solid var(--el-border-color); background: var(--el-fill-color-blank); border-radius: 6px; padding: 5px 10px; font-size: 12px; cursor: pointer; }
.action-btn:hover { border-color: var(--el-color-primary-light-5); }
.action-btn.primary { border-color: var(--el-color-primary); color: var(--el-color-primary); }
.action-btn.danger { border-color: var(--el-color-danger-light-5); color: var(--el-color-danger); }
.action-btn:disabled { opacity: .6; cursor: default; }
.section-details > summary { list-style: none; cursor: pointer; display: flex; align-items: center; gap: 6px; margin-bottom: 0; }
.section-details > summary::-webkit-details-marker { display: none; }
.section-details > summary::before { content: "▸"; color: var(--el-text-color-secondary); font-size: 10px; }
.section-details[open] > summary { margin-bottom: 7px; }
.section-details[open] > summary::before { content: "▾"; }
.candidate-table { width: 100%; border-collapse: collapse; font-size: 11px; }
.candidate-table th { text-align: left; color: var(--el-text-color-secondary); font-weight: 500; border-bottom: 1px solid var(--el-border-color-lighter); padding: 4px 5px; }
.candidate-table td { border-bottom: 1px solid var(--el-border-color-lighter); padding: 5px; vertical-align: top; }
.candidate-table code { font-family: ui-monospace, monospace; font-size: 10px; overflow-wrap: anywhere; }
.candidate-metric { margin-left: 6px; color: var(--el-text-color-secondary); }
.attempt-diff { color: var(--el-text-color-secondary); }
.attempt-reason { color: var(--el-text-color-secondary); font-style: italic; }
.execution-row { display: flex; align-items: center; gap: 12px; padding: 2px 6px; margin: 0 -6px; border-radius: 6px; }
.execution-row + .execution-row { margin-top: 4px; }
.execution-row.active { background: var(--el-color-primary-light-9); }
.batch-pick { flex: 1; display: flex; flex-direction: column; gap: 1px; min-width: 0; border: 0; background: transparent; padding: 3px 0; text-align: left; font: inherit; cursor: pointer; }
.batch-pick.static { cursor: default; }
.batch-pick:not(.static):hover .batch-id { color: var(--el-color-primary); }
.batch-id { font-size: 12px; color: var(--el-text-color-primary); font-variant-numeric: tabular-nums; }
.batch-meta { font-size: 10px; color: var(--el-text-color-secondary); }
.detail-group + .detail-group { margin-top: 12px; padding-top: 10px; border-top: 1px solid var(--el-border-color-lighter); }
.detail-group .detail-list { margin-top: 6px; }
.record-download { display: block; margin-top: 8px; }
.detail-facts.recorded { margin-top: 6px; }
.link-btn { border: 0; background: transparent; color: var(--el-color-primary); cursor: pointer; font-size: 11px; padding: 0; }
.temp-chart { display: block; width: 100%; height: auto; }
.temp-chart .series { fill: none; stroke: var(--el-color-primary); stroke-width: 1.6; stroke-linejoin: round; stroke-linecap: round; }
.temp-chart .grid { stroke: var(--el-border-color-lighter); stroke-width: 1; }
.temp-chart .target { stroke: var(--el-color-warning); stroke-width: 1; stroke-dasharray: 4 3; }
.temp-chart .axis-label { fill: var(--el-text-color-secondary); font-size: 10px; font-variant-numeric: tabular-nums; }
.temp-chart .target-label { fill: var(--el-color-warning); font-size: 10px; }
.evidence.good { color: var(--el-color-success); }
.evidence.bad { color: var(--el-color-danger); }
.audit-line { margin: 0; font-size: 11px; }
.detail-empty { align-self: center; margin: auto; }
.detail-title-row { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; }
.detail-title { font-size: 15px; font-weight: 600; }
.detail-subtitle { margin-top: 3px; font-size: 11px; color: var(--el-text-color-secondary); }
.result-card { border-left-width: 3px; }
.result-accept { border-left-color: var(--el-color-success); background: var(--el-color-success-light-9); }
.result-reject { border-left-color: var(--el-color-danger); background: var(--el-color-danger-light-9); }
.result-inconclusive { border-left-color: var(--el-color-warning); background: var(--el-color-warning-light-9); }
.result-neutral { border-left-color: var(--el-border-color); }
.result-line { display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px; margin-bottom: 8px; }
.round-table { width: 100%; margin-top: 8px; border-collapse: collapse; font-size: 11px; font-variant-numeric: tabular-nums; }
.round-table th { text-align: left; font-weight: 500; color: var(--el-text-color-secondary); padding: 3px 6px 3px 0; border-bottom: 1px solid var(--el-border-color-lighter); }
.round-table td { padding: 3px 6px 3px 0; }
.round-table .muted { color: var(--el-text-color-secondary); }
.round-table .not-reached { color: var(--el-color-warning); }
.result-answer { font-size: 14px; font-weight: 600; }
.result-reason { font-size: 11px; color: var(--el-text-color-regular); }
.block-label { font-size: 12px; font-weight: 600; margin-bottom: 6px; }
.nested-details { margin-top: 8px; font-size: 11px; }
.nested-details summary { position: relative; list-style: none; cursor: pointer; display: flex; align-items: center; color: var(--el-text-color-secondary); }
.nested-details summary::-webkit-details-marker { display: none; }
/* The arrow hangs in the card padding, so the label lines up with the rows above. */
.nested-details summary::before { content: "▸"; font-size: 10px; position: absolute; left: -11px; }
.nested-details[open] summary { margin-bottom: 6px; }
.nested-details[open] summary::before { content: "▾"; }
.detail-facts { display: grid; grid-template-columns: 100px 1fr; gap: 3px 6px; margin: 0; font-size: 11px; }
.detail-facts > div { display: contents; }
.detail-facts dt { color: var(--el-text-color-secondary); }
.detail-facts dd { margin: 0; font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
.detail-card { border: 1px solid var(--el-border-color-lighter); border-radius: 8px; padding: 10px 12px; }
.card-title { font-size: 12px; font-weight: 600; margin-bottom: 7px; }
.detail-list { margin: 0; padding-left: 18px; font-size: 11px; display: flex; flex-direction: column; gap: 4px; }
.protocol-source { margin: 0; padding: 8px; border-radius: 6px; background: var(--el-fill-color-light); font-size: 11px; line-height: 1.45; overflow-x: auto; white-space: pre-wrap; }
</style>
