import { afterEach, expect, test, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ActivityHistory from './ActivityHistory.vue'

const response = (status, data) => ({ ok: status >= 200 && status < 300, status, json: async () => data })
const activity = {
  id: '11111111-1111-4111-8111-111111111111', date: '2026-11-23', started_at: '2026-11-23T09:00:00Z',
  sport: 'running', duration_minutes: 60, distance_km: 10, has_conflict: true,
}
const page = (month, offset, items = [activity]) => ({
  month, range: { start: `${month}-01`, end_exclusive: '2026-12-01' }, sport: null,
  items, total: items.length, limit: 50, offset, has_more: false,
  sports: { running: { sessions: items.length, duration_minutes: 60, distance_km: 10 }, cycling: { sessions: 0, duration_minutes: 0, distance_km: 0 }, strength: { sessions: 0, duration_minutes: 0 }, swimming: { sessions: 0, duration_minutes: 0, distance_km: 0 }, other: { sessions: 0, duration_minutes: 0, distance_km: 0 } },
  conflicted_activities: 1, totals_provisional: true,
})

afterEach(() => vi.restoreAllMocks())

test('loads monthly activity, provisional totals, and an accessible detail link', async () => {
  const fetch = vi.spyOn(globalThis, 'fetch').mockResolvedValue(response(200, page('2026-11', 0)))
  const wrapper = mount(ActivityHistory, { props: { month: '2026-11', sport: 'all', offset: 0 } })
  await flushPromises()

  expect(fetch).toHaveBeenCalledWith('/api/web/activities?month=2026-11&limit=50&offset=0', expect.objectContaining({ credentials: 'same-origin' }))
  expect(wrapper.text()).toContain('Coincidencia pendiente')
  expect(wrapper.text()).toContain('23 nov 2026')
  expect(wrapper.text()).toContain('totales pueden incluir duplicados')
  expect(wrapper.get('a[href^="/activities/"]').attributes('href')).toContain('sport=all')

  await wrapper.get('#history-sport').setValue('swimming')
  expect(wrapper.emitted('navigate').at(-1)).toEqual(['/history/2026-11', { sport: 'swimming', offset: 0 }])
  wrapper.unmount()
})

test('shows an empty month and handles request failures with retry', async () => {
  const fetch = vi.spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(response(200, page('2026-11', 0, [])))
    .mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValueOnce(response(200, page('2026-11', 0, [])))
  const wrapper = mount(ActivityHistory, { props: { month: '2026-11' } })
  await flushPromises()
  expect(wrapper.text()).toContain('No hay actividades para este mes y filtro.')
  await wrapper.setProps({ offset: 50 })
  await flushPromises()
  expect(wrapper.text()).toContain('offline')
  await wrapper.get('.history-state button').trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('No hay actividades para este mes y filtro.')
  wrapper.unmount()
})

test('ignores a monthly response whose JSON resolves after the month changes', async () => {
  let resolveOld
  const oldJson = new Promise((resolve) => { resolveOld = resolve })
  const fetch = vi.spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce({ ok: true, status: 200, json: () => oldJson })
    .mockResolvedValueOnce(response(200, page('2026-12', 0, [])))
  const wrapper = mount(ActivityHistory, { props: { month: '2026-11' } })
  await flushPromises()
  await wrapper.setProps({ month: '2026-12' })
  await flushPromises()
  resolveOld(page('2026-11', 0))
  await flushPromises()

  expect(fetch).toHaveBeenCalledTimes(2)
  expect(wrapper.text()).toContain('2026')
  expect(wrapper.text()).toContain('No hay actividades para este mes y filtro.')
  expect(wrapper.text()).not.toContain('Coincidencia pendiente')
  wrapper.unmount()
})