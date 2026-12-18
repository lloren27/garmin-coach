import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import App from './App.vue'

const response = (status, data) => ({ ok: status >= 200 && status < 300, status, json: async () => data })
const activityId = '11111111-1111-4111-8111-111111111111'
const account = { account_id: 'a', owner_id: 'owner', email: 'me@test', csrf_token: 'csrf' }
const followingMonth = (month) => {
  const [year, number] = month.split('-').map(Number)
  return new Date(Date.UTC(year, number, 1)).toISOString().slice(0, 7) + '-01'
}
const dashboard = {
  week: { start: '2026-11-23', end: '2026-11-29', in_progress: true, today_incomplete: true },
  sports: { running: { sessions: 1, duration_minutes: 60, distance_km: 10 }, cycling: { sessions: 1, duration_minutes: 90, distance_km: 40 }, strength: { sessions: 1, duration_minutes: 30 } },
  activities: [{ id: activityId, date: '2026-11-23', sport: 'running', duration_minutes: 60, distance_km: 10 }],
  data_status: 'fresh', last_sync_at: '2026-11-29T10:00:00Z', providers: { activity: {}, wellness: {} },
  totals_provisional: true, conflicted_activities: 1,
}
const monthlyPage = (month, offset, sport = null) => ({
  month, range: { start: `${month}-01`, end_exclusive: followingMonth(month) }, sport,
  items: [{ id: activityId, date: `${month}-11`, started_at: '2026-11-11T10:00:00Z', sport: 'running', duration_minutes: 60, distance_km: 10, has_conflict: true }],
  total: 51, limit: 50, offset, has_more: offset === 0,
  sports: { running: { sessions: 1, duration_minutes: 60, distance_km: 10 }, cycling: { sessions: 0, duration_minutes: 0, distance_km: 0 }, strength: { sessions: 0, duration_minutes: 0 }, swimming: { sessions: 0, duration_minutes: 0, distance_km: 0 }, other: { sessions: 0, duration_minutes: 0, distance_km: 0 } },
  conflicted_activities: 1, totals_provisional: true,
})
const activityDetail = {
  id: activityId, date: '2026-11-11', started_at: '2026-11-11T10:00:00Z', sport: 'running',
  duration_minutes: 60, distance_km: 10, duration_s: 3600, avg_hr: 145, max_hr: 170,
  sources: ['garmin'], has_conflict: true,
}

afterEach(() => vi.restoreAllMocks())
beforeEach(() => window.history.replaceState({}, '', '/'))

test('shows login then weekly sports from the API', async () => {
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
    if (url === '/api/web/me') return response(401, {})
    if (url === '/api/web/session') return response(200, account)
    if (url === '/api/web/dashboard') return response(200, dashboard)
    throw new Error(`unexpected ${url}`)
  })
  const wrapper = mount(App, { attachTo: document.body })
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
  expect(wrapper.text()).toContain('Última sincronización recibida')
  expect(wrapper.text()).toContain('Sincronización recibida recientemente')
  expect(wrapper.text()).not.toContain('Datos recientes')
  expect(wrapper.text()).toContain('los totales pueden incluir duplicados')
  wrapper.unmount()
})

test('navigates summary → history → detail → history preserving month, sport, and page', async () => {
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
    if (url === '/api/web/me') return response(401, {})
    if (url === '/api/web/session') return response(200, account)
    if (url === '/api/web/dashboard') return response(200, dashboard)
    if (url.startsWith('/api/web/activities?')) {
      const params = new URLSearchParams(url.split('?')[1])
      return response(200, monthlyPage(params.get('month'), Number(params.get('offset')), params.get('sport')))
    }
    if (url === `/api/web/activities/${activityId}`) return response(200, activityDetail)
    throw new Error(`unexpected ${url}`)
  })
  const wrapper = mount(App, { attachTo: document.body })
  await flushPromises()
  await wrapper.find('input[type="email"]').setValue('me@test')
  await wrapper.find('input[type="password"]').setValue('strong-passphrase-123')
  await wrapper.find('form').trigger('submit')
  await flushPromises()

  await wrapper.findAll('.app-nav a')[1].trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('Histórico')
  const madridParts = new Intl.DateTimeFormat('en', { timeZone: 'Europe/Madrid', year: 'numeric', month: '2-digit' }).formatToParts(new Date())
  expect(window.location.pathname).toBe(`/history/${madridParts.find((part) => part.type === 'year').value}-${madridParts.find((part) => part.type === 'month').value}`)
  expect(document.activeElement.id).toBe('history-title')

  await wrapper.get('#history-month').setValue('2026-10')
  await flushPromises()
  const month = window.location.pathname.split('/').pop()
  expect(month).toBe('2026-10')
  await wrapper.get('.pagination button:last-child').trigger('click')
  await flushPromises()
  expect(window.location.search).toContain('offset=50')
  await wrapper.get('#history-sport').setValue('cycling')
  await flushPromises()
  expect(window.location.search).toContain('sport=cycling')
  expect(window.location.search).toContain('offset=0')
  await wrapper.get('.pagination button:last-child').trigger('click')
  await flushPromises()
  expect(window.location.search).toContain('offset=50')

  await wrapper.get(`a[href^="/activities/${activityId}"]`).trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('Frecuencia cardíaca media')
  expect(wrapper.text()).toContain('coincidencia pendiente')
  await wrapper.get('.detail-view button').trigger('click')
  await flushPromises()
  expect(window.location.pathname).toBe(`/history/${month}`)
  expect(window.location.search).toContain('sport=cycling')
  expect(window.location.search).toContain('offset=50')
  expect(wrapper.text()).toContain('Página 2')
  expect(fetch).toHaveBeenCalledWith(expect.stringContaining('sport=cycling'), expect.objectContaining({ credentials: 'same-origin' }))
  wrapper.unmount()
})

test('direct monthly URL and popstate restore the requested view', async () => {
  window.history.replaceState({}, '', '/history/2026-11?sport=running&offset=50')
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
    if (url === '/api/web/me') return response(200, account)
    if (url.startsWith('/api/web/activities?')) return response(200, monthlyPage('2026-11', 50, 'running'))
    if (url === '/api/web/dashboard') return response(200, dashboard)
    throw new Error(`unexpected ${url}`)
  })
  const wrapper = mount(App)
  await flushPromises()
  expect(wrapper.text()).toContain('Página 2')
  expect(fetch).toHaveBeenCalledWith('/api/web/activities?month=2026-11&limit=50&offset=50&sport=running', expect.anything())

  window.history.pushState({}, '', '/')
  window.dispatchEvent(new PopStateEvent('popstate'))
  await flushPromises()
  expect(wrapper.text()).toContain('Resumen semanal')
  wrapper.unmount()
})

test('direct chat URL restores authenticated chat history', async () => {
  window.history.replaceState({}, '', '/chat')
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
    if (url === '/api/web/me') return response(200, account)
    if (url === '/api/web/chat/jobs') return response(200, { jobs: [], since: null })
    throw new Error(`unexpected ${url}`)
  })
  const wrapper = mount(App)
  await flushPromises()

  expect(wrapper.text()).toContain('Pregunta al coach')
  expect(wrapper.find('.app-nav a[aria-current="page"]').text()).toBe('Coach')
  expect(fetch).toHaveBeenCalledWith('/api/web/chat/jobs', expect.objectContaining({ credentials: 'same-origin' }))
  wrapper.unmount()
})

test('direct plan URL loads the authenticated plan view', async () => {
  window.history.replaceState({}, '', '/plan')
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
    if (url === '/api/web/me') return response(200, account)
    if (url === '/api/web/training-plan') return response(200, {
      state: 'current',
      plan: {
        start_date: '2026-12-01', end_date: '2026-12-07', objective: 'Preparar una carrera',
        sessions: [{ id: 's1', date: '2026-12-02', session_type: 'easy', status: 'planned', title: 'Rodaje suave' }],
      },
    })
    throw new Error(`unexpected ${url}`)
  })
  const wrapper = mount(App)
  await flushPromises()

  expect(fetch).toHaveBeenCalledWith('/api/web/training-plan', expect.objectContaining({ credentials: 'same-origin' }))
  expect(wrapper.text()).toContain('Plan de entrenamiento')
  expect(wrapper.text()).toContain('Preparar una carrera')
  expect(wrapper.text()).toContain('Rodaje suave')
  expect(wrapper.find('.app-nav a[aria-current="page"]').text()).toBe('Plan')
  wrapper.unmount()
})

test('direct detail URL renders the activity and a not-found response stays private', async () => {
  window.history.replaceState({}, '', `/activities/${activityId}?from=history&month=2026-11&sport=running&offset=50`)
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
    if (url === '/api/web/me') return response(200, account)
    if (url === `/api/web/activities/${activityId}`) return response(404, {})
    if (url.startsWith('/api/web/activities?')) return response(200, monthlyPage('2026-11', 50, 'running'))
    throw new Error(`unexpected ${url}`)
  })
  const wrapper = mount(App)
  await flushPromises()
  expect(fetch).toHaveBeenCalledWith(`/api/web/activities/${activityId}`, expect.anything())
  expect(wrapper.text()).toContain('No se encontró esta actividad.')
  await wrapper.find('.detail-view button').trigger('click')
  await flushPromises()
  expect(window.location.pathname).toBe('/history/2026-11')
  expect(window.location.search).toContain('sport=running')
  expect(window.location.search).toContain('offset=50')
  wrapper.unmount()
})

test('a document reload resets historical pagination before requesting fresh data', async () => {
  window.history.replaceState({}, '', '/history/2026-11?sport=cycling&offset=50')
  vi.spyOn(performance, 'getEntriesByType').mockReturnValue([{ type: 'reload' }])
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
    if (url === '/api/web/me') return response(200, account)
    if (url.startsWith('/api/web/activities?')) return response(200, monthlyPage('2026-11', 0, 'cycling'))
    throw new Error(`unexpected ${url}`)
  })
  const wrapper = mount(App)
  await flushPromises()

  expect(window.location.search).toContain('offset=0')
  expect(fetch).toHaveBeenCalledWith('/api/web/activities?month=2026-11&limit=50&offset=0&sport=cycling', expect.anything())
  wrapper.unmount()
})

test('a late history response cannot restore private data after logout', async () => {
  let resolveHistory
  const historyRequest = new Promise((resolve) => { resolveHistory = resolve })
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
    if (url === '/api/web/me') return response(200, account)
    if (url === '/api/web/dashboard') return response(200, dashboard)
    if (url.startsWith('/api/web/activities?')) return historyRequest
    if (url === '/api/web/session') return response(200, {})
    throw new Error(`unexpected ${url}`)
  })
  const wrapper = mount(App)
  await flushPromises()
  await wrapper.findAll('.app-nav a')[1].trigger('click')
  await flushPromises()
  await wrapper.get('button').trigger('click')
  await flushPromises()
  resolveHistory(response(200, monthlyPage('2026-11', 0)))
  await flushPromises()

  expect(wrapper.text()).toContain('Acceder')
  expect(wrapper.text()).not.toContain('Histórico')
  expect(fetch).toHaveBeenCalledWith('/api/web/session', expect.objectContaining({ method: 'DELETE' }))
  wrapper.unmount()
})

test('a 401 from a private view returns to login and clears private content', async () => {
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
    if (url === '/api/web/me') return response(200, account)
    if (url === '/api/web/dashboard') return response(200, dashboard)
    if (url.startsWith('/api/web/activities?')) return response(401, {})
    throw new Error(`unexpected ${url}`)
  })
  const wrapper = mount(App)
  await flushPromises()
  await wrapper.findAll('.app-nav a')[1].trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('Acceder')
  expect(wrapper.text()).not.toContain('Área privada')
  wrapper.unmount()
})


test('wellness navigation follows session capability', async () => {
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
    if (url === '/api/web/me') return response(200, { ...account, wellness_enabled: false })
    if (url === '/api/web/dashboard') return response(200, dashboard)
    throw new Error(`unexpected ${url}`)
  })
  const wrapper = mount(App)
  await flushPromises()
  expect(wrapper.find('a[href="/wellness"]').exists()).toBe(false)
  wrapper.unmount()
})

test('wellness view loads the selected owner day when enabled', async () => {
  window.history.replaceState({}, '', '/wellness')
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
    if (url === '/api/web/me') return response(200, { ...account, wellness_enabled: true })
    if (url.startsWith('/api/web/wellness?date=')) return response(200, { date: url.split('=')[1], steps: { source: 'zepp', value: 42 } })
    throw new Error(`unexpected ${url}`)
  })
  const wrapper = mount(App)
  await flushPromises()
  expect(wrapper.find('a[href="/wellness"]').exists()).toBe(true)
  expect(wrapper.text()).toContain('42')
  expect(wrapper.text()).toContain('Zepp')
  const dateInput = wrapper.get('#wellness-date')
  const today = dateInput.element.value
  const previous = wrapper.get('button[aria-label="Día anterior"]')
  const next = wrapper.get('button[aria-label="Día siguiente"]')
  expect(next.element.disabled).toBe(true)
  await dateInput.setValue('2024-03-01')
  await previous.trigger('click')
  await flushPromises()
  expect(dateInput.element.value).toBe('2024-02-29')
  expect(fetch).toHaveBeenCalledWith('/api/web/wellness?date=2024-02-29', expect.any(Object))
  await next.trigger('click')
  await flushPromises()
  expect(dateInput.element.value).toBe('2024-03-01')
  await dateInput.setValue(today)
  expect(next.element.disabled).toBe(true)
  wrapper.unmount()
})

test('weekly summary shows intensity, load comparison and form', async () => {
  const enriched = {
    ...dashboard,
    activities: [{ ...dashboard.activities[0], training_load: 88, intensity: { level: 'hard', basis: 'training_effect', value: 4.2 } }],
    load: { total: 320, by_sport: { running: 88, cycling: 232 }, previous_weeks_average: 400, previous_weeks_counted: 4, change_pct: -20, sessions_with_load: 2, sessions: 3 },
    form: { date: '2026-11-29', ctl: 63, atl: 80, tsb: -17, source: 'intervals', status: 'productive', ctl_change_7d: 3 },
  }
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
    if (url === '/api/web/me') return response(200, account)
    if (url === '/api/web/dashboard') return response(200, enriched)
    throw new Error(`unexpected ${url}`)
  })
  const wrapper = mount(App, { attachTo: document.body })
  await flushPromises()
  const text = wrapper.text()
  expect(text).toContain('Dura')
  expect(text).toContain('carga 88')
  expect(text).toContain('320')
  expect(text).toContain('−20 %')
  expect(text).toContain('Media de las 4 semanas anteriores: 400')
  expect(text).toContain('1 sesión no tiene dato de carga')
  expect(text).toContain('Cargando')
  expect(text).toContain('+3 en 7 días')
  expect(text).toContain('−17')
  expect(text).toContain('intervals.icu')
  wrapper.unmount()
})

test('weekly summary without form data shows an empty state', async () => {
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
    if (url === '/api/web/me') return response(200, account)
    if (url === '/api/web/dashboard') return response(200, { ...dashboard, form: null })
    throw new Error(`unexpected ${url}`)
  })
  const wrapper = mount(App, { attachTo: document.body })
  await flushPromises()
  expect(wrapper.text()).toContain('Sin datos de forma')
  wrapper.unmount()
})
