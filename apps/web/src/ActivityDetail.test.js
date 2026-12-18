import { afterEach, expect, test, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ActivityDetail from './ActivityDetail.vue'

const response = (status, data) => ({ ok: status >= 200 && status < 300, status, json: async () => data })
const activityId = '11111111-1111-4111-8111-111111111111'

afterEach(() => vi.restoreAllMocks())

test('shows allowlisted detail metrics, source names, and conflict warning', async () => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(response(200, {
    id: activityId, date: '2026-11-23', started_at: '2026-11-23T09:00:00Z', sport: 'running',
    duration_minutes: 60, distance_km: 12.5, duration_s: 3599, avg_hr: 145, max_hr: 170,
    sources: ['garmin', 'strava'], has_conflict: true,
  }))
  const wrapper = mount(ActivityDetail, { props: { activityId } })
  await flushPromises()

  expect(wrapper.text()).toContain('Carrera')
  expect(wrapper.text()).toContain('12.5 km')
  expect(wrapper.text()).toContain('Frecuencia cardíaca media')
  expect(wrapper.text()).toContain('garmin')
  expect(wrapper.text()).toContain('strava')
  expect(wrapper.text()).toContain('coincidencia pendiente')
  wrapper.unmount()
})

test('renders missing optional metrics as Sin dato and excludes strength distance', async () => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(response(200, {
    id: activityId, date: '2026-11-23', started_at: null, sport: 'strength',
    duration_minutes: null, distance_km: null, sources: [], has_conflict: false,
  }))
  const wrapper = mount(ActivityDetail, { props: { activityId } })
  await flushPromises()

  expect(wrapper.text()).toContain('Hora local: Sin dato')
  expect(wrapper.text()).toContain('Sin dato')
  expect(wrapper.text()).not.toContain('Distancia')
  expect(wrapper.text()).toContain('Proveedores')
  wrapper.unmount()
})

test('distinguishes not-found, network errors, and expired sessions', async () => {
  const fetch = vi.spyOn(globalThis, 'fetch')
    .mockResolvedValueOnce(response(404, {}))
    .mockRejectedValueOnce(new Error('offline'))
    .mockResolvedValueOnce(response(401, {}))
  const wrapper = mount(ActivityDetail, { props: { activityId } })
  await flushPromises()
  expect(wrapper.text()).toContain('No se encontró esta actividad.')

  await wrapper.setProps({ activityId: '22222222-2222-4222-8222-222222222222' })
  await flushPromises()
  expect(wrapper.text()).toContain('offline')

  await wrapper.setProps({ activityId: '33333333-3333-4333-8333-333333333333' })
  await flushPromises()
  expect(wrapper.emitted('unauthorized')).toHaveLength(1)
  expect(fetch).toHaveBeenCalledTimes(3)
  wrapper.unmount()
})
test('shows sport-specific metrics, name and intensity', async () => {
  vi.spyOn(globalThis, 'fetch').mockResolvedValue(response(200, {
    id: activityId, date: '2026-11-23', started_at: '2026-11-23T09:00:00Z', sport: 'cycling',
    duration_minutes: 120, distance_km: 60, sources: ['garmin'], has_conflict: false, name: 'Vuelta a la Marjal',
    intensity: { level: 'moderate', basis: 'intensity_factor', value: 0.82 },
    metrics: { normalized_power_w: 230, intensity_factor: 0.82, training_load: 120, decoupling_pct: 3.1, indoor: true },
  }))
  const wrapper = mount(ActivityDetail, { props: { activityId } })
  await flushPromises()
  const text = wrapper.text()
  expect(text).toContain('Vuelta a la Marjal')
  expect(text).toContain('Moderada')
  expect(text).toContain('según la potencia (IF 0.82)')
  expect(text).toContain('Potencia normalizada')
  expect(text).toContain('230 W')
  expect(text).toContain('3.1 %')
  expect(text).toContain('En interior')
  expect(text).not.toContain('Ritmo medio')
  wrapper.unmount()
})
