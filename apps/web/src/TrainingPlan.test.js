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
function editablePlan(overrides = {}) {
  return {
    state: 'current', capabilities: { activity_links: true, activity_writes: true },
    plan: { ...plan.plan, id: 'plan-a', revision: 1,
      sessions: [{ ...plan.plan.sessions[0], sport: 'running', activities: [], ...overrides }] },
  }
}

function setupEditable(initial = editablePlan()) {
  let current = structuredClone(initial)
  const history = { plans: [
    { id: 'plan-a', objective: 'Actual', start_date: '2026-01-01', end_date: '2026-01-07' },
    { id: 'plan-b', objective: 'Anterior', start_date: '2025-12-01', end_date: '2025-12-07' },
  ] }
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, options = {}) => {
    if (url === '/api/web/training-plan') return response(200, current)
    if (url.endsWith('/history')) return response(200, history)
    if (url.endsWith('/activity-suggestions')) return response(200, { activities: [{
      id: 'activity-a', date: '2026-01-02', started_at: '2026-01-01T23:30:00+00:00',
      sport: 'running', duration_minutes: 60, distance_km: 10.13, has_conflict: true,
    }] })
    if (options.method) {
      const body = JSON.parse(options.body)
      expect(body.expected_revision).toBe(current.plan.revision)
      current.plan.revision++
      const session = current.plan.sessions[0]
      if (options.method === 'POST') session.activities.push({ id: body.activity_id, date: '2026-01-02', sport: 'running' })
      if (options.method === 'DELETE') session.activities = []
      if (options.method === 'PATCH') session.status = body.status
      return response(200, { revision: current.plan.revision })
    }
    if (url.endsWith('/plan-b')) return response(200, { ...current, state: 'finished', plan: { ...current.plan, id: 'plan-b', objective: 'Plan anterior' } })
    return response(200, current)
  })
  return { fetch, current }
}

function button(wrapper, label) {
  return wrapper.findAll('button').find(item => item.text() === label)
}

test.each([undefined, false])('keeps Stage 1 read only when capability is %s', async (enabled) => {
  const data = structuredClone(plan)
  if (enabled !== undefined) data.capabilities = { activity_links: enabled }
  const fetch = vi.spyOn(globalThis, 'fetch').mockResolvedValue(response(200, data))
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  expect(wrapper.text()).not.toContain('Buscar actividades')
  expect(wrapper.find('#training-plan-select').exists()).toBe(false)
  expect(fetch).toHaveBeenCalledTimes(1)
  wrapper.unmount()
})

test('loads historical plans and their sessions', async () => {
  const { fetch } = setupEditable()
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  await wrapper.get('#training-plan-select').setValue('plan-b')
  await flushPromises()
  expect(wrapper.text()).toContain('Plan anterior')
  expect(fetch).toHaveBeenCalledWith('/api/web/training-plan/plan-b', expect.objectContaining({ credentials: 'same-origin' }))
  wrapper.unmount()
})

test('renders projected activity metrics and formats start time in Madrid', async () => {
  setupEditable()
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  await button(wrapper, 'Buscar actividades').trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('60 min')
  expect(wrapper.text()).toContain('10.13 km')
  expect(wrapper.text()).toContain('Conflicto detectado')
  expect(wrapper.text()).toMatch(/0:30/)
  wrapper.unmount()
})

test('keeps linked activities and suggestions readable when writes are disabled', async () => {
  const initial = editablePlan({ activities: [{
    id: 'linked-a', sport: 'running', date: '2026-01-02', started_at: null,
    duration_minutes: null, distance_km: null, has_conflict: false,
  }] })
  initial.capabilities.activity_writes = false
  const { fetch } = setupEditable(initial)
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  expect(wrapper.text()).toContain('Actividades vinculadas')
  expect(wrapper.text()).toContain('Carrera')
  expect(button(wrapper, 'Desvincular')).toBeUndefined()
  expect(wrapper.find('#result-session-a').exists()).toBe(false)
  await button(wrapper, 'Buscar actividades').trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('10.13 km')
  expect(button(wrapper, 'Vincular')).toBeUndefined()
  expect(fetch.mock.calls.filter(([, options]) => options?.method)).toHaveLength(0)
  wrapper.unmount()
})

test('links, confirms, explicitly reopens and unlinks using revisions and CSRF', async () => {
  const { fetch } = setupEditable()
  const wrapper = mount(TrainingPlan, { props: { account: { csrf_token: 'csrf' } } })
  await flushPromises()
  await button(wrapper, 'Buscar actividades').trigger('click')
  await flushPromises()
  await button(wrapper, 'Vincular').trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('resultado pendiente de confirmar')
  await wrapper.get('#result-session-a').setValue('completed_as_planned')
  await button(wrapper, 'Guardar resultado').trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('Completada según lo previsto')
  expect(button(wrapper, 'Desvincular')).toBeUndefined()
  expect(wrapper.text()).toContain('reabre primero')
  await button(wrapper, 'Reabrir sesión').trigger('click')
  await flushPromises()
  await button(wrapper, 'Desvincular').trigger('click')
  await flushPromises()
  const mutations = fetch.mock.calls.filter(([, options]) => options?.method)
  expect(mutations.map(([, options]) => JSON.parse(options.body).expected_revision)).toEqual([1, 2, 3, 4])
  expect(mutations.every(([, options]) => options.headers['X-CSRF-Token'] === 'csrf')).toBe(true)
  expect(wrapper.text()).toContain('No hay actividades vinculadas.')
  wrapper.unmount()
})

test('offers only permitted results and shows multiple links separately', async () => {
  setupEditable(editablePlan({ activities: [
    { id: 'a', sport: 'running', date: '2026-01-02' }, { id: 'b', sport: 'running', date: '2026-01-03' },
  ] }))
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  expect(wrapper.findAll('.training-activity-list li')).toHaveLength(2)
  expect(wrapper.get('#result-session-a').text()).toContain('Completada parcialmente')
  expect(wrapper.get('#result-session-a').text()).not.toContain('Completada manualmente')
  expect(wrapper.get('#result-session-a').text()).not.toContain('No realizada')
  wrapper.unmount()
})

test('a 409 reloads the plan without replaying the write', async () => {
  const { fetch } = setupEditable(editablePlan({ activities: [{ id: 'a', sport: 'running', date: '2026-01-02' }] }))
  const original = fetch.getMockImplementation()
  fetch.mockImplementation((url, options = {}) => options.method ? Promise.resolve(response(409, {})) : original(url, options))
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  await wrapper.get('#result-session-a').setValue('partially_completed')
  await button(wrapper, 'Guardar resultado').trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('El plan ha cambiado')
  expect(fetch.mock.calls.filter(([, options]) => options?.method)).toHaveLength(1)
  expect(fetch.mock.calls.some(([url]) => url.endsWith('/plan-a'))).toBe(true)
  wrapper.unmount()
})

test('disables operations while a write is pending', async () => {
  const { fetch } = setupEditable(editablePlan({ activities: [{ id: 'a', sport: 'running', date: '2026-01-02' }] }))
  const original = fetch.getMockImplementation()
  let finish
  fetch.mockImplementation((url, options = {}) => options.method ? new Promise(resolve => { finish = resolve }) : original(url, options))
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  await wrapper.get('#result-session-a').setValue('partially_completed')
  await button(wrapper, 'Guardar resultado').trigger('click')
  expect(button(wrapper, 'Guardar resultado').attributes('disabled')).toBeDefined()
  expect(wrapper.get('#training-plan-select').attributes('disabled')).toBeDefined()
  finish(response(200, { revision: 2 }))
  await flushPromises()
  expect(fetch.mock.calls.filter(([, options]) => options?.method)).toHaveLength(1)
  wrapper.unmount()
})

test.each([403, 404, 422, 503])('shows an actionable error for status %s', async (status) => {
  const { fetch } = setupEditable(editablePlan({ activities: [{ id: 'a', sport: 'running', date: '2026-01-02' }] }))
  const original = fetch.getMockImplementation()
  fetch.mockImplementation((url, options = {}) => options.method ? Promise.resolve(response(status, {})) : original(url, options))
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  await wrapper.get('#result-session-a').setValue('partially_completed')
  await button(wrapper, 'Guardar resultado').trigger('click')
  await flushPromises()
  expect(wrapper.get('[role="alert"]').text()).toBeTruthy()
  wrapper.unmount()
})

test('reports expired authentication during a write', async () => {
  const { fetch } = setupEditable(editablePlan({ activities: [{ id: 'a', sport: 'running', date: '2026-01-02' }] }))
  const original = fetch.getMockImplementation()
  fetch.mockImplementation((url, options = {}) => options.method ? Promise.resolve(response(401, {})) : original(url, options))
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  await wrapper.get('#result-session-a').setValue('partially_completed')
  await button(wrapper, 'Guardar resultado').trigger('click')
  await flushPromises()
  expect(wrapper.emitted('unauthorized')).toHaveLength(1)
  wrapper.unmount()
})

test('hides result confirmation until an activity is linked', async () => {
  setupEditable()
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  expect(wrapper.find('#result-session-a').exists()).toBe(false)
  wrapper.unmount()
})

test('shows a connection error without replaying the operation', async () => {
  const { fetch } = setupEditable(editablePlan({ activities: [{ id: 'a', sport: 'running', date: '2026-01-02' }] }))
  const original = fetch.getMockImplementation()
  fetch.mockImplementation((url, options = {}) => options.method ? Promise.reject(new TypeError('Failed to fetch')) : original(url, options))
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  await wrapper.get('#result-session-a').setValue('partially_completed')
  await button(wrapper, 'Guardar resultado').trigger('click')
  await flushPromises()
  expect(wrapper.get('[role="alert"]').text()).toContain('No se pudo conectar')
  expect(fetch.mock.calls.filter(([, options]) => options?.method)).toHaveLength(1)
  wrapper.unmount()
})

test('requires a reload if the write succeeded but refreshing failed', async () => {
  const { fetch } = setupEditable(editablePlan({ activities: [{ id: 'a', sport: 'running', date: '2026-01-02' }] }))
  const original = fetch.getMockImplementation()
  fetch.mockImplementation((url, options = {}) => url.endsWith('/plan-a') && !options.method
    ? Promise.resolve(response(503, {})) : original(url, options))
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  await wrapper.get('#result-session-a').setValue('partially_completed')
  await button(wrapper, 'Guardar resultado').trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('El cambio se guardó')
  expect(wrapper.text()).toContain('Recargar plan')
  expect(button(wrapper, 'Guardar resultado')).toBeUndefined()
  wrapper.unmount()
})

test('keeps new component controls collapsed and searches each component separately', async () => {
  const data = editablePlan({ components: [
    { id: 'cycling', position: 0, sport: 'cycling' },
    { id: 'running', position: 1, sport: 'running' },
  ], activities: [] })
  data.capabilities.components = true
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async url => response(200,
    url.endsWith('/history') ? { plans: [] } : url.includes('/activity-suggestions') ? { activities: [] } : data))
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  const details = wrapper.get('.training-components details')
  expect(details.attributes('open')).toBeUndefined()
  expect(details.get('summary').text()).toContain('Añadir nuevo tramo de deporte')
  expect(wrapper.find('#result-session-a').exists()).toBe(false)
  const groups = wrapper.findAll('.training-component')
  await groups[0].get('button').trigger('click')
  await flushPromises()
  await groups[1].get('button').trigger('click')
  await flushPromises()
  expect(fetch.mock.calls.some(([url]) => url.includes('component_id=cycling'))).toBe(true)
  expect(fetch.mock.calls.some(([url]) => url.includes('component_id=running'))).toBe(true)
  expect(wrapper.get('.training-suggestions h4').text()).toContain('Carrera')
  wrapper.unmount()
})

test('Stage 2b shows brick coverage and requires explicit substitution confirmation', async () => {
  const data = editablePlan({ sport: 'multisport', components: [
    { id: 'cycling', position: 0, sport: 'cycling' },
    { id: 'running', position: 1, sport: 'running' },
  ], activities: [{ id: 'bike', component_id: 'cycling', date: '2026-01-02', sport: 'cycling' }] })
  data.capabilities.components = true
  const calls = []
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, options = {}) => {
    calls.push([url, options])
    if (url.endsWith('/history')) return response(200, { plans: [] })
    if (url.includes('/activity-suggestions')) return response(200, { activities: [{ id: 'sub', sport: 'swimming', date: '2026-01-02' }] })
    if (options.method) return response(200, { revision: 2 })
    return response(200, data)
  })
  const wrapper = mount(TrainingPlan, { props: { account: { csrf_token: 'csrf' } } })
  await flushPromises()
  expect(wrapper.text()).toContain('Deportes previstos y realizados')
  expect(wrapper.find('#result-session-a').text()).not.toContain('Completada según lo previsto')
  await wrapper.findAll('.training-component')[1].get('button').trigger('click')
  await flushPromises()
  await wrapper.find('input[type="checkbox"]').setValue(true)
  await flushPromises()
  expect(calls.some(([url]) => url.includes('component_id=running') && url.includes('include_other_sports=true'))).toBe(true)
  expect(button(wrapper, 'Vincular').attributes('disabled')).toBeDefined()
  await wrapper.findAll('input[type="checkbox"]')[1].setValue(true)
  await button(wrapper, 'Vincular').trigger('click')
  await flushPromises()
  const call = calls.find(([url, opts]) => url.endsWith('/activities') && opts.method === 'POST')
  expect(JSON.parse(call[1].body)).toEqual({ expected_revision: 1, activity_id: 'sub', component_id: 'running', confirm_substitution: true })
  wrapper.unmount()
})

test('Stage 2b offers a completed result only when every component is covered', async () => {
  const data = editablePlan({ components: [
    { id: 'a', position: 0, sport: 'cycling' }, { id: 'b', position: 1, sport: 'running' },
  ], activities: [
    { id: 'x', component_id: 'a', sport: 'cycling', date: '2026-01-02' },
    { id: 'y', component_id: 'b', sport: 'running', date: '2026-01-02' },
  ] })
  data.capabilities.components = true
  vi.spyOn(globalThis, 'fetch').mockImplementation(async url => response(200, url.endsWith('/history') ? { plans: [] } : data))
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  expect(wrapper.get('#result-session-a').text()).toContain('Completada según lo previsto')
  wrapper.unmount()
})

test('Stage 2b capability off keeps the existing single-session interface', async () => {
  const data = editablePlan({ components: [{ id: 'a', position: 0, sport: 'running' }] })
  data.capabilities.components = false
  setupEditable(data)
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  expect(wrapper.text()).not.toContain('Tramos previstos')
  expect(wrapper.text()).toContain('Buscar actividades')
  wrapper.unmount()
})


test('explains why a multi-component session cannot be edited when Stage 2b is off', async () => {
  const data = editablePlan({ sport: 'multisport', activities: [] })
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, options = {}) => {
    if (url.endsWith('/history')) return response(200, { plans: [] })
    if (url.endsWith('/activity-suggestions')) return response(200, { activities: [{ id: 'a', sport: 'running', date: '2026-01-02' }] })
    if (options.method === 'POST') return response(409, { detail: 'Multiple components require Stage 2b' })
    return response(200, data)
  })
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  await button(wrapper, 'Buscar actividades').trigger('click')
  await flushPromises()
  await button(wrapper, 'Vincular').trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('Esta sesión tiene varios tramos. Activa Stage 2b para modificarla.')
  wrapper.unmount()
})


test('closed sessions hide linking controls and keep corrections in a collapsed editor', async () => {
  const data = editablePlan({ status: 'completed_as_planned', components: [
    { id: 'a', position: 0, sport: 'cycling' }, { id: 'b', position: 1, sport: 'running' },
  ], activities: [{ id: 'x', component_id: 'a', sport: 'cycling', date: '2026-01-02' }] })
  data.capabilities.components = true
  setupEditable(data)
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  expect(wrapper.find('#selected-session-a').exists()).toBe(false)
  expect(wrapper.text()).not.toContain('Buscar otro deporte para sustituir')
  expect(button(wrapper, 'Buscar actividades')).toBeUndefined()
  const editor = wrapper.get('details.training-edit')
  expect(editor.attributes('open')).toBeUndefined()
  expect(editor.get('summary').text()).toContain('Editar resultado y vínculos')
  expect(editor.text()).toContain('Reabrir sesión')
  expect(editor.findAll('button').some(item => item.text() === 'Desvincular')).toBe(false)
  wrapper.unmount()
})

test('groups activities by planned component order and preserves the original title and metrics', async () => {
  const data = editablePlan({ title: 'Rodaje original', intensity: 'suave', duration_min: 30, duration_max: 50, distance_km: 8,
    components: [{ id: 'b', position: 1, sport: 'running' }, { id: 'a', position: 0, sport: 'cycling' }],
    activities: [{ id: 'run', component_id: 'b', sport: 'running', date: '2026-01-02', duration_minutes: 25, distance_km: 5 },
      { id: 'bike', component_id: 'a', sport: 'cycling', date: '2026-01-02', duration_minutes: 40, distance_km: 20 }] })
  data.capabilities.components = true
  setupEditable(data)
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  expect(wrapper.get('.training-session-card h3').text()).toBe('Ciclismo + Carrera')
  expect(wrapper.text()).toContain('Título original: Rodaje original')
  expect(wrapper.text()).toContain('Previsto: 30–50 min')
  expect(wrapper.text()).toContain('Previsto: 8 km')
  expect(wrapper.text()).toContain('Intensidad prevista: suave')
  expect(wrapper.findAll('.training-session-targets svg').length).toBeGreaterThan(0)
  const groups = wrapper.findAll('.training-component')
  expect(groups[0].get('.training-component-title').text()).toContain('Previsto')
  expect(groups[0].get('.training-component-title strong').text()).toBe('Ciclismo')
  expect(groups[0].text()).toContain('Realizado: Ciclismo')
  expect(groups[0].text()).toContain('20 km')
  expect(groups[0].text()).not.toContain('5 km')
  expect(groups[1].text()).toContain('Realizado: Carrera')
  expect(groups[1].text()).toContain('5 km')
  expect(wrapper.text()).not.toContain('25 km')
  wrapper.unmount()
})

test('partial brick makes uncovered components clear without inventing metrics', async () => {
  const data = editablePlan({ status: 'partially_completed', duration_min: null, distance_km: null,
    components: [{ id: 'a', position: 0, sport: 'cycling' }, { id: 'b', position: 1, sport: 'running' }],
    activities: [{ id: 'x', component_id: 'a', sport: 'cycling', date: '2026-01-02' }] })
  data.capabilities.components = true
  setupEditable(data)
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  expect(wrapper.findAll('.training-component')[1].text()).toContain('Sin actividad vinculada')
  expect(wrapper.text()).not.toContain('Intensidad prevista')
  expect(wrapper.text()).not.toContain(' km')
  wrapper.unmount()
})

test('confirmed substitution distinguishes planned and performed sports', async () => {
  const data = editablePlan({ status: 'substituted', components: [{ id: 'a', position: 0, sport: 'running' }],
    activities: [{ id: 'x', component_id: 'a', sport: 'cycling', date: '2026-01-02', substitution_confirmed: true }] })
  data.capabilities.components = true
  setupEditable(data)
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  expect(wrapper.get('.training-component-title strong').text()).toBe('Carrera')
  expect(wrapper.text()).toContain('Realizado: Ciclismo')
  expect(wrapper.text()).toContain('Sustitución confirmada · Carrera → Ciclismo')
  expect(wrapper.text()).toContain('Sustituida por otro deporte')
  wrapper.unmount()
})

function bikeWorkout(environment = 'outdoor') {
  return {
    environment, total_s: environment === 'indoor' ? 4320 : 5400, ftp: 253, formats: ['zwo', 'fit', 'mrc'],
    variants: {
      outdoor: { duration_min: 90, estimated_load: 58 },
      indoor: { duration_min: 72, estimated_load: 58, note: 'En rodillo, modo ERG con el fichero.', warning: 'Más de 3 h en rodillo es duro.' },
    },
    profile: [
      { start_s: 0, duration_s: 600, low: 0.45, high: 0.65, kind: 'warmup', zone: 'z2', label: 'Calentamiento' },
      { start_s: 600, duration_s: 720, low: 0.95, high: 0.95, kind: 'interval', zone: 'z4', label: 'Umbral' },
      { start_s: 1320, duration_s: 1200, low: 1, high: 1, kind: 'freeride', zone: 'free', label: 'Test' },
    ],
  }
}

test('shows the workout profile, both versions with the same load and export links', async () => {
  setupEditable(editablePlan({ sport: 'cycling', title: 'Rodaje suave', workout: bikeWorkout() }))
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  expect(wrapper.findAll('.workout-bar')).toHaveLength(3)
  expect(wrapper.find('.workout-bar[data-zone="free"]').exists()).toBe(true)
  expect(wrapper.find('.workout-profile svg').attributes('aria-label')).toContain('1 h 30')
  expect(wrapper.text()).toContain('Exterior · 1 h 30')
  expect(wrapper.text()).toContain('Rodillo · 1 h 12')
  expect(wrapper.text()).toContain('Misma carga en las dos opciones: 58 TSS')
  expect(wrapper.text()).toContain('Cualquiera de las dos cuenta para el plan')
  expect(wrapper.text()).not.toContain('modo ERG')
  expect(wrapper.find('.training-workout-sync').exists()).toBe(false)
  expect(wrapper.text()).toContain('tu sincronización envía sola las sesiones')
  const links = wrapper.findAll('.training-workout-export a').map(a => a.attributes('href'))
  expect(links).toEqual(['zwo', 'fit', 'mrc'].map(f => `/api/web/training-plan/plan-a/sessions/session-a/workout.${f}?environment=outdoor`))
  await wrapper.findAll('.workout-bar')[1].trigger('mouseenter')
  expect(wrapper.find('.workout-hover').text()).toBe('Umbral · 12 min · 240 W')
  wrapper.unmount()
})

test('switches a session to the trainer with revision and CSRF', async () => {
  let current = editablePlan({ sport: 'cycling', title: 'Rodaje suave', workout: bikeWorkout() })
  const fetch = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, options = {}) => {
    if (url.endsWith('/history')) return response(200, { plans: [] })
    if (options.method === 'PATCH') {
      expect(url).toBe('/api/web/training-plan/plan-a/sessions/session-a/environment')
      expect(options.headers['X-CSRF-Token']).toBe('csrf')
      expect(JSON.parse(options.body)).toEqual({ expected_revision: 1, environment: 'indoor' })
      current = structuredClone(current)
      current.plan.revision = 2
      current.plan.sessions[0].workout = bikeWorkout('indoor')
      return response(200, { revision: 2 })
    }
    return response(200, current)
  })
  const wrapper = mount(TrainingPlan, { props: { account: { csrf_token: 'csrf' } } })
  await flushPromises()
  await wrapper.findAll('.environment-option')[1].trigger('click')
  await flushPromises()
  expect(fetch.mock.calls.some(([, o]) => o?.method === 'PATCH')).toBe(true)
  expect(wrapper.findAll('.environment-option')[1].attributes('aria-pressed')).toBe('true')
  expect(wrapper.text()).toContain('La carga prevista es la misma')
  expect(wrapper.text()).toContain('modo ERG')
  expect(wrapper.text()).toContain('Más de 3 h en rodillo')
  expect(wrapper.find('.training-workout-export a').attributes('href')).toContain('environment=indoor')
  wrapper.unmount()
})

test('running sessions have no workout block', async () => {
  setupEditable()
  const wrapper = mount(TrainingPlan)
  await flushPromises()
  expect(wrapper.find('.training-workout').exists()).toBe(false)
  wrapper.unmount()
})

test('marks sessions already sent to intervals.icu and pending updates', async () => {
  setupEditable(editablePlan({ sport: 'cycling', title: 'Rodaje suave', workout: { ...bikeWorkout(), intervals: 'sent' } }))
  let wrapper = mount(TrainingPlan)
  await flushPromises()
  expect(wrapper.get('.training-workout-sync').text()).toBe('Enviado a intervals.icu')
  wrapper.unmount()
  vi.restoreAllMocks()
  setupEditable(editablePlan({ sport: 'cycling', title: 'Rodaje suave', workout: { ...bikeWorkout('indoor'), intervals: 'updating' } }))
  wrapper = mount(TrainingPlan)
  await flushPromises()
  expect(wrapper.get('.training-workout-sync').attributes('data-state')).toBe('updating')
  expect(wrapper.text()).toContain('Se actualizará en intervals.icu')
  wrapper.unmount()
})
