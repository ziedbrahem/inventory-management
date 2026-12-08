<template>
  <div class="restocking">
    <div class="page-header">
      <h2>{{ t('restocking.title') }}</h2>
      <p>{{ t('restocking.description') }}</p>
    </div>

    <div v-if="loading" class="loading">{{ t('common.loading') }}</div>
    <div v-else-if="error" class="error">{{ error }}</div>
    <div v-else>
      <div v-if="confirmation" class="banner success-banner">
        {{ t('restocking.success', {
          orderNumber: confirmation.order_number,
          total: formatMoney(confirmation.total_cost),
          date: formatDate(confirmation.expected_delivery)
        }) }}
        <router-link to="/orders" class="banner-link">{{ t('restocking.viewOrders') }}</router-link>
      </div>
      <div v-if="submitError" class="banner error-banner">{{ submitError }}</div>
      <div v-if="refreshError" class="banner error-banner">{{ refreshError }}</div>

      <div class="card">
        <div class="budget-row">
          <label for="budget-slider" class="budget-label">{{ t('restocking.budget') }}</label>
          <span class="budget-value">{{ formatMoney(budget) }}</span>
        </div>
        <input
          id="budget-slider"
          type="range"
          class="budget-slider"
          min="0"
          :max="sliderMax"
          step="500"
          v-model.number="budget"
        />
        <div class="budget-hint">{{ t('restocking.budgetHint') }}</div>
      </div>

      <div class="stats-grid">
        <div class="stat-card info">
          <div class="stat-label">{{ t('restocking.summary.selectedItems') }}</div>
          <div class="stat-value">{{ selectedLines.length }}</div>
        </div>
        <div :class="['stat-card', overBudget ? 'danger' : 'success']">
          <div class="stat-label">{{ t('restocking.summary.selectedTotal') }}</div>
          <div class="stat-value">{{ formatMoney(selectedTotal) }}</div>
        </div>
        <div :class="['stat-card', overBudget ? 'danger' : 'success']">
          <div class="stat-label">{{ t('restocking.summary.remaining') }}</div>
          <div class="stat-value">{{ formatMoney(remainingBudget) }}</div>
        </div>
        <div class="stat-card warning">
          <div class="stat-label">{{ t('orders.submittedOrders.leadTime') }}</div>
          <div class="stat-value delivery-value">
            {{ selectedLines.length ? t('restocking.summary.delivery', { count: longestLeadTime }) : t('restocking.summary.noDelivery') }}
          </div>
        </div>
      </div>

      <div v-if="overBudget" class="banner warning-banner">{{ t('restocking.overBudget') }}</div>

      <div class="card">
        <div class="card-header">
          <h3 class="card-title">{{ t('restocking.recommendations') }} ({{ rows.length }})</h3>
          <button class="place-order-btn" :disabled="!canSubmit" @click="placeOrder">
            {{ submitting ? t('restocking.placing') : t('restocking.placeOrder') }}
          </button>
        </div>

        <div v-if="rows.length === 0" class="empty-state">{{ t('restocking.empty') }}</div>
        <div v-else class="table-container">
          <table>
            <thead>
              <tr>
                <th class="col-check">{{ t('restocking.table.select') }}</th>
                <th>{{ t('restocking.table.sku') }}</th>
                <th>{{ t('restocking.table.name') }}</th>
                <th>{{ t('restocking.table.trend') }}</th>
                <th>{{ t('restocking.table.needed') }}</th>
                <th>{{ t('restocking.table.quantity') }}</th>
                <th>{{ t('restocking.table.unitCost') }}</th>
                <th>{{ t('restocking.table.lineTotal') }}</th>
                <th>{{ t('restocking.table.leadTime') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="row in rows" :key="row.sku" :class="{ 'row-off': !row.selected }">
                <td class="col-check"><input type="checkbox" v-model="row.selected" :aria-label="row.sku" /></td>
                <td><strong>{{ row.sku }}</strong></td>
                <td>{{ translateProductName(row.name) }}</td>
                <td>
                  <span :class="['badge', row.trend]">{{ t(`trends.${row.trend}`) }}</span>
                </td>
                <td>{{ row.needed }}</td>
                <td>
                  <input
                    type="number"
                    class="qty-input"
                    :class="{ invalid: !isQuantityValid(row) }"
                    min="1"
                    :max="row.needed"
                    step="1"
                    v-model.number="row.quantity"
                  />
                </td>
                <td>{{ formatMoney(row.unit_cost, 2) }}</td>
                <td><strong>{{ formatMoney(lineTotal(row), 2) }}</strong></td>
                <td>{{ row.lead_time_days }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</template>

<script>
import { ref, computed, watch, onMounted, onBeforeUnmount } from 'vue'
import { api } from '../api'
import { useI18n } from '../composables/useI18n'
import { formatCurrency, formatCurrencyWithDecimals } from '../utils/currency'

const STEP = 500
const DEBOUNCE_MS = 300

export default {
  name: 'Restocking',
  setup() {
    const { t, currentCurrency, currentLocale, translateProductName } = useI18n()

    const loading = ref(true)
    const error = ref(null)
    const submitError = ref(null)
    const refreshError = ref(null)
    const confirmation = ref(null)
    const submitting = ref(false)

    const budget = ref(0)
    const sliderMax = ref(0)
    const rows = ref([])

    let debounceTimer = null
    let requestId = 0
    // Set while we assign the budget programmatically so the watcher does not double-fetch
    let skipWatch = false

    const formatMoney = (amount, decimals = 0) => {
      return decimals > 0
        ? formatCurrencyWithDecimals(amount, currentCurrency.value, decimals)
        : formatCurrency(amount, currentCurrency.value)
    }

    const formatDate = (value) => {
      if (!value || isNaN(new Date(value).getTime())) return '-'
      return new Date(value).toLocaleDateString(currentLocale.value === 'ja' ? 'ja-JP' : 'en-US', {
        year: 'numeric', month: 'short', day: 'numeric'
      })
    }

    // Seed editable rows from an API response (replaces any user edits)
    const seedRows = (lines) => {
      rows.value = lines.map(l => ({ ...l, selected: true }))
    }

    // Fetch recommendations for the current budget. The request id discards stale responses
    // when the slider moves faster than the server answers.
    const fetchRecommendations = async () => {
      const id = ++requestId
      try {
        const data = await api.getRestockRecommendations(budget.value)
        if (id !== requestId) return
        seedRows(data.lines)
        error.value = null
        refreshError.value = null
      } catch (err) {
        if (id !== requestId) return
        const message = t('restocking.errorLoad') + ': ' + err.message
        // After the first load, show refresh failures inline instead of replacing
        // the whole page (which would also hide an order confirmation banner).
        if (loading.value) error.value = message
        else refreshError.value = message
      }
    }

    // First load: no budget -> learn max_budget, then default to about half (rounded to step)
    const initialLoad = async () => {
      try {
        const data = await api.getRestockRecommendations()
        sliderMax.value = Math.ceil(data.max_budget / STEP) * STEP
        const initialBudget = Math.round(sliderMax.value / 2 / STEP) * STEP
        // Only arm the skip flag if the assignment will actually trigger the watcher;
        // otherwise it would stay set and swallow the user's first slider move.
        if (initialBudget !== budget.value) {
          skipWatch = true
          budget.value = initialBudget
        }
        await fetchRecommendations()
      } catch (err) {
        error.value = t('restocking.errorLoad') + ': ' + err.message
      } finally {
        loading.value = false
      }
    }

    watch(budget, () => {
      if (skipWatch) {
        skipWatch = false
        return
      }
      clearTimeout(debounceTimer)
      debounceTimer = setTimeout(fetchRecommendations, DEBOUNCE_MS)
    })

    const isQuantityValid = (row) => {
      const q = row.quantity
      return Number.isInteger(q) && q >= 1 && q <= row.needed
    }

    const lineTotal = (row) => {
      const q = Number(row.quantity)
      return Number.isFinite(q) ? q * row.unit_cost : 0
    }

    const selectedLines = computed(() => rows.value.filter(r => r.selected))
    const selectedTotal = computed(() => selectedLines.value.reduce((sum, r) => sum + lineTotal(r), 0))
    const remainingBudget = computed(() => budget.value - selectedTotal.value)
    // Small epsilon avoids float noise flagging an exactly-on-budget selection
    const overBudget = computed(() => selectedTotal.value > budget.value + 0.005)
    const longestLeadTime = computed(() => Math.max(0, ...selectedLines.value.map(r => r.lead_time_days)))
    const canSubmit = computed(() =>
      selectedLines.value.length > 0 &&
      selectedLines.value.every(isQuantityValid) &&
      !overBudget.value &&
      !submitting.value
    )

    const placeOrder = async () => {
      if (!canSubmit.value) return
      submitting.value = true
      submitError.value = null
      confirmation.value = null
      try {
        const lines = selectedLines.value.map(r => ({ sku: r.sku, quantity: r.quantity }))
        confirmation.value = await api.createRestockOrder(lines)
        await fetchRecommendations()
      } catch (err) {
        // Prefer the server's detail message (string for 400, array for 422 validation errors)
        const detail = err.response?.data?.detail
        submitError.value = typeof detail === 'string' ? detail : t('restocking.errorSubmit')
      } finally {
        submitting.value = false
      }
    }

    onMounted(initialLoad)
    onBeforeUnmount(() => clearTimeout(debounceTimer))

    return {
      t, loading, error, submitError, refreshError, confirmation, submitting,
      budget, sliderMax, rows,
      selectedLines, selectedTotal, remainingBudget, overBudget, longestLeadTime, canSubmit,
      formatMoney, formatDate, isQuantityValid, lineTotal, placeOrder, translateProductName
    }
  }
}
</script>

<style scoped>
.budget-row {
  display: flex;
  justify-content: space-between;
  align-items: baseline;
  margin-bottom: 0.75rem;
}

.budget-label {
  font-weight: 600;
  color: #0f172a;
}

.budget-value {
  font-size: 1.5rem;
  font-weight: 700;
  color: #0f172a;
}

.budget-slider {
  width: 100%;
  accent-color: #3b82f6;
}

.budget-hint {
  margin-top: 0.5rem;
  font-size: 0.813rem;
  color: #64748b;
}

.delivery-value {
  font-size: 1.125rem;
}

.banner {
  padding: 0.875rem 1rem;
  border-radius: 8px;
  margin-bottom: 1.25rem;
  font-size: 0.938rem;
  border: 1px solid;
}

.success-banner {
  background: #f0fdf4;
  border-color: #86efac;
  color: #166534;
}

.error-banner {
  background: #fef2f2;
  border-color: #fca5a5;
  color: #991b1b;
}

.warning-banner {
  background: #fef2f2;
  border-color: #fca5a5;
  color: #dc2626;
  font-weight: 600;
}

.banner-link {
  margin-left: 0.75rem;
  color: #2563eb;
  font-weight: 600;
}

.place-order-btn {
  padding: 0.5rem 1.25rem;
  background: #0f172a;
  color: white;
  border: none;
  border-radius: 6px;
  font-weight: 600;
  cursor: pointer;
}

.place-order-btn:disabled {
  background: #cbd5e1;
  cursor: not-allowed;
}

.qty-input {
  width: 80px;
  padding: 0.25rem 0.5rem;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
}

.qty-input.invalid {
  border-color: #dc2626;
  background: #fef2f2;
}

.col-check {
  width: 70px;
}

.row-off {
  opacity: 0.5;
}

.empty-state {
  padding: 2rem;
  text-align: center;
  color: #64748b;
}
</style>
