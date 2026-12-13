import { afterEach, expect, test, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import TrainingPlan from './TrainingPlan.vue'

const response = (status, data) => ({ ok: status >= 200 && status < 300, status, json: async () => data })
const plan = {
  state: 'current',
  plan: {
    start_date: '2026-01-01', end_date: '2026-01-07', objective: 'Preparar una carrera',
    phases: [{ name: 'Base', start_date: '2026-01-01', end_date: '2026-01-07', secret: 'private' }],
    sessions: [{
      id: 'session-a', date: '2026-01-02', session_type: 'easy', status: 'planned',
      title: 'Rodaje tranquilo', duration_min: 45, owner_id: 'private-owner', hidden: 'private',
    }],
    document: { hidden: 'private' },
  },
}

afterEach(() => vi.restoreAllMocks())

test('renders the plan and only projected fields', async () => {
  const fetch = vi.spyOn(globalThis, 'fetch').mockResolvedValue(response(200, plan))
  const wrapper = mount(TrainingPlan)
  await flushPromises()

  expect(fetch).toHaveBeenCalledWith('/api/web/training-plan', expect.objectContaining({ credentials: 'same-origin' }))
  expect(wrapper.text()).toContain('Preparar una carrera')
  expect(wrapper.text()).toContain('Rodaje tranquilo')
  expect(wrapper.text()).toContain('45 min')
  expect(wrapper.text()).not.toContain('private')
  wrapper.unmount()
})

test('shows an explicit empty state', async () => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(response(200, { state: 'none', plan: null }))
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  expect(wrapper.text()).toContain('No hay un plan de entrenamiento activo disponible.')
  wrapper.unmount()
})

test('keeps sessions visible after a plan finishes', async () => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(response(200, { ...plan, state: 'finished' }))
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  expect(wrapper.text()).toContain('Finalizado')
  expect(wrapper.text()).toContain('Este plan ya terminó')
  expect(wrapper.text()).toContain('Rodaje tranquilo')
  wrapper.unmount()
})

test('offers retry after a load error', async () => {
  const fetch = vi.spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(response(503, {}))
    .mockResolvedValueOnce(response(200, { state: 'none', plan: null }))
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  expect(wrapper.text()).toContain('No se pudo cargar el plan.')
  await wrapper.get('button').trigger('click')
  await flushPromises()
  expect(fetch).toHaveBeenCalledTimes(2)
  expect(wrapper.text()).toContain('No hay un plan de entrenamiento activo disponible.')
  wrapper.unmount()
})

test('notifies the parent when the session expires', async () => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(response(401, {}))
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  expect(wrapper.emitted('unauthorized')).toHaveLength(1)
  wrapper.unmount()
})