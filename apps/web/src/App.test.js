import { afterEach, expect, test, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import App from './App.vue'

const response = (status, data) => ({ ok: status >= 200 && status < 300, status, json: async () => data })

afterEach(() => vi.restoreAllMocks())

test('shows login then weekly sports from the API', async () => {
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
    if (url === '/api/web/me') return response(401, {})
    if (url === '/api/web/session') return response(200, { account_id: 'a', owner_id: 'owner', email: 'me@test', csrf_token: 'csrf' })
    if (url === '/api/web/dashboard') return response(200, {
      week: { start: '2026-11-23', end: '2026-11-29', in_progress: true, today_incomplete: true },
      sports: { running: { sessions: 1, duration_minutes: 60, distance_km: 10 }, cycling: { sessions: 1, duration_minutes: 90, distance_km: 40 }, strength: { sessions: 1, duration_minutes: 30 } },
      activities: [{ id: 'run', date: '2026-11-23', sport: 'running', duration_minutes: 60, distance_km: 10 }],
      data_status: 'fresh', last_sync_at: '2026-11-29T10:00:00Z', providers: { activity: {}, wellness: {} },
    })
    throw new Error(`unexpected ${url}`)
  })
  const wrapper = mount(App)
  await flushPromises()
  expect(wrapper.text()).toContain('Acceder')
  await wrapper.find('input[type="email"]').setValue('me@test')
  await wrapper.find('input[type="password"]').setValue('strong-passphrase-123')
  await wrapper.find('form').trigger('submit')
  await flushPromises()
  expect(fetch).toHaveBeenCalledWith('/api/web/dashboard', expect.anything())
  expect(wrapper.text()).toContain('Carrera')
  expect(wrapper.text()).toContain('Ciclismo')
  expect(wrapper.text()).toContain('Fuerza')
  expect(wrapper.text()).toContain('Semana en curso')
  wrapper.unmount()
})
