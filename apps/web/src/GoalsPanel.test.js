import { afterEach, expect, test, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import GoalsPanel from './GoalsPanel.vue'

const response = (status, data) => ({ ok: status >= 200 && status < 300, status, json: async () => data })
const castellon = {
  id: 'e1', name: 'Castellón Gravel Race', sports: ['gravel'], start_date: '2027-02-21', city: 'Castellón',
  country: 'ES', courses: [{ name: 'Largo', distance_km: 110 }], visibility: 'public', mine: false,
}
const goal = { id: 'g1', priority: 'A', course_name: 'Largo', target: { kind: 'finish' }, status: 'active',
  intervals_export: 'none', event: castellon }

afterEach(() => vi.restoreAllMocks())

function router(routes) {
  return vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, init = {}) => {
    const key = `${init.method || 'GET'} ${String(url).split('?')[0]}`
    const handler = routes[key]
    if (!handler) throw new Error(`unexpected ${key}`)
    return typeof handler === 'function' ? handler(url, init) : handler
  })
}

test('lists goals and searches events', async () => {
  const fetch = router({
    'GET /api/web/goals': response(200, { goals: [goal] }),
    'GET /api/web/events': response(200, { events: [castellon] }),
  })
  const wrapper = mount(GoalsPanel, { props: { account: { csrf_token: 'csrf' } } })
  await flushPromises()
  expect(wrapper.text()).toContain('Castellón Gravel Race')
  expect(wrapper.text()).toContain('Largo')
  expect(wrapper.find('#goal-q').exists()).toBe(false)
  expect(wrapper.text()).not.toContain('¿Cambia algo esta semana?')
  await wrapper.findAll('button').find((b) => b.text() === 'Añadir objetivo').trigger('click')
  await wrapper.find('#goal-q').setValue('castellon')
  await wrapper.find('form.goal-search').trigger('submit')
  await flushPromises()
  expect(fetch.mock.calls.some(([url]) => String(url).startsWith('/api/web/events?q=castellon'))).toBe(true)
  expect(wrapper.text()).toContain('Elegir como objetivo')
  wrapper.unmount()
})

test('creates a goal from a search result and offers intervals export with confirmation', async () => {
  let posted
  let patched
  let goalsCall = 0
  router({
    'GET /api/web/goals': () => response(200, { goals: goalsCall++ ? [goal] : [] }),
    'GET /api/web/events': response(200, { events: [castellon] }),
    'POST /api/web/goals': (_url, init) => { posted = JSON.parse(init.body); return response(200, goal) },
    'PATCH /api/web/goals/g1': (_url, init) => { patched = { body: JSON.parse(init.body), headers: init.headers }; return response(200, goal) },
  })
  const wrapper = mount(GoalsPanel, { props: { account: { csrf_token: 'csrf' } } })
  await flushPromises()
  await wrapper.find('form.goal-search').trigger('submit')
  await flushPromises()
  await wrapper.findAll('button').find((b) => b.text() === 'Elegir como objetivo').trigger('click')
  await wrapper.find('#goal-priority').setValue('B')
  await wrapper.find('form.goal-form').trigger('submit')
  await flushPromises()
  expect(posted).toEqual({ event_id: 'e1', priority: 'B', course_name: 'Largo', target: { kind: 'finish' } })
  expect(wrapper.text()).toContain('¿Añadir a tu calendario de intervals.icu')
  await wrapper.findAll('button').find((b) => b.text() === 'Sí, añadir').trigger('click')
  await flushPromises()
  expect(patched.body).toEqual({ export_to_intervals: true })
  expect(patched.headers['X-CSRF-Token']).toBe('csrf')
  wrapper.unmount()
})

test('empty search opens the create form, warns of duplicates, then creates event and goal in one step', async () => {
  const bodies = []
  let goalBody
  let goalsCall = 0
  router({
    'GET /api/web/goals': () => response(200, { goals: goalsCall++ ? [{ ...goal, event: { ...castellon, id: 'e2' } }] : [] }),
    'GET /api/web/events': response(200, { events: [] }),
    'POST /api/web/events': (url, init) => {
      bodies.push({ url: String(url), body: JSON.parse(init.body) })
      return String(url).includes('force=true')
        ? response(200, { created: true, event: { ...castellon, id: 'e2', mine: true } })
        : response(200, { created: false, duplicates: [castellon] })
    },
    'POST /api/web/goals': (_u, init) => { goalBody = JSON.parse(init.body); return response(200, { ...goal, event: castellon }) },
  })
  const wrapper = mount(GoalsPanel, { props: { account: { csrf_token: 'csrf' } } })
  await flushPromises()
  await wrapper.find('#goal-q').setValue('Castellon gravel')
  await wrapper.find('form.goal-search').trigger('submit')
  await flushPromises()
  expect(wrapper.find('#event-name').element.value).toBe('Castellon gravel')
  await wrapper.find('#event-date').setValue('2027-02-21')
  await wrapper.find('#event-priority').setValue('B')
  await wrapper.find('form.goal-form').trigger('submit')
  await flushPromises()
  expect(wrapper.text()).toContain('¿Es alguno de estos?')
  expect(goalBody).toBeUndefined()
  await wrapper.findAll('button').find((b) => b.text() === 'No, es otro: crearlo y añadirlo').trigger('click')
  await flushPromises()
  expect(bodies[1].url).toContain('force=true')
  expect(bodies[0].body).toMatchObject({ name: 'Castellon gravel', sports: ['running'], start_date: '2027-02-21', visibility: 'public' })
  expect(goalBody).toMatchObject({ event_id: 'e2', priority: 'B', target: { kind: 'finish' } })
  expect(wrapper.text()).toContain('añadido a tus objetivos')
  expect(wrapper.find('.goal-list').text()).toContain('Castellón Gravel Race')
  expect(wrapper.find('#event-name').exists()).toBe(false)
  wrapper.unmount()
})

test('shows upcoming catalogue events without searching', async () => {
  router({
    'GET /api/web/goals': response(200, { goals: [] }),
    'GET /api/web/events': response(200, { events: [{ ...castellon, mine: true }] }),
  })
  const wrapper = mount(GoalsPanel, { props: { account: { csrf_token: 'csrf' } } })
  await flushPromises()
  expect(wrapper.text()).toContain('Próximos eventos del catálogo')
  expect(wrapper.text()).toContain('creado por ti')
  wrapper.unmount()
})

test('unauthorized emits event', async () => {
  router({ 'GET /api/web/goals': response(401, {}) })
  const wrapper = mount(GoalsPanel)
  await flushPromises()
  expect(wrapper.emitted('unauthorized')).toBeTruthy()
  wrapper.unmount()
})

test('previews a goal plan and saves it only after confirmation', async () => {
  const calls = []
  const preview = {
    sessions: [{ sequence: 0, date: '2026-12-19', title: 'Umbral', duration_min: 75, description: '3×12 min. Potencia objetivo: 253–281 W.' }],
    goal_plan: { ctl: 63.3, tsb: 5.4, readiness: 'normal', reasons: [], week_load_planned: 480, week_load_target: 479,
      macro: [{ week_start: '2026-12-14', phase: 'build', label: 'Construcción', target_load: 479, events: [] },
        { week_start: '2027-02-15', phase: 'race', label: 'Semana de carrera', target_load: 251, events: [{ name: 'Castellón Gravel Race', date: '2027-02-21' }] }] },
  }
  router({
    'GET /api/web/goals': response(200, { goals: [goal] }),
    'POST /api/web/goals/plan/preview': (_u, init) => { calls.push(['preview', JSON.parse(init.body)]); return response(200, { plan: preview }) },
    'POST /api/web/goals/plan': (_u, init) => { calls.push(['save', JSON.parse(init.body)]); return response(200, { plan_id: 'p1' }) },
  })
  const wrapper = mount(GoalsPanel, { props: { account: { csrf_token: 'csrf' } } })
  await flushPromises()
  await wrapper.find('#plan-hours').setValue('8')
  await wrapper.findAll('button').find((b) => b.text() === 'Crear mi plan').trigger('click')
  await flushPromises()
  expect(calls[0][1]).toEqual({ availability: { days: [1, 2, 3, 5, 6], long_day: 6, strength_sessions: 1, secondary_sessions: 3, weekly_hours: 8 }, fatigue_reported: false })
  expect(wrapper.text()).toContain('Umbral')
  expect(wrapper.text()).toContain('🏁 Castellón Gravel Race')
  await wrapper.findAll('button').find((b) => b.text() === 'Usar este plan').trigger('click')
  expect(calls.filter((c) => c[0] === 'save')).toHaveLength(0)
  await wrapper.findAll('button').find((b) => b.text() === 'Sí, guardar plan').trigger('click')
  await flushPromises()
  expect(calls.at(-1)[1].confirm).toBe(true)
  expect(wrapper.text()).toContain('Plan guardado como tu plan activo')
  expect(wrapper.find('a[href="/plan"]').exists()).toBe(true)
  expect(wrapper.text()).toContain('¿Cambia algo esta semana?')
  wrapper.unmount()
})

test('adjustment is proposed first and applied only after confirmation', async () => {
  const bodies = []
  router({
    'GET /api/web/goals': response(200, { goals: [goal] }),
    'GET /api/web/training-plan': response(200, { plan: { id: 'p1', end_date: '2999-01-01' } }),
    'POST /api/web/goals/plan/adjust': (_u, init) => {
      const body = JSON.parse(init.body)
      bodies.push(body)
      return response(200, body.confirm ? { saved: true, proposal: {} } : { saved: false, proposal: {
        summary: 'Bajo la carga.', load_before: 480, load_after: 300, removed: [{ date: '2026-12-19', title: 'Umbral', duration_min: 75 }],
        added: [{ date: '2026-12-19', title: 'Rodaje suave', duration_min: 60 }] } })
    },
  })
  const wrapper = mount(GoalsPanel, { props: { account: { csrf_token: 'csrf' } } })
  await flushPromises()
  await wrapper.findAll('button').find((b) => b.text() === 'Proponer ajuste').trigger('click')
  await flushPromises()
  expect(bodies[0].reason).toBe('fatigue')
  expect(bodies[0].confirm).toBeUndefined()
  expect(wrapper.text()).toContain('480 → 300 TSS')
  await wrapper.findAll('button').find((b) => b.text() === 'Aplicar ajuste').trigger('click')
  await wrapper.findAll('button').find((b) => b.text() === 'Sí, aplicar').trigger('click')
  await flushPromises()
  expect(bodies[1].confirm).toBe(true)
  expect(wrapper.text()).toContain('Ajuste aplicado')
  wrapper.unmount()
})

test('edits own event distance and goal target', async () => {
  const mine = { ...castellon, mine: true, courses: [{ name: 'Largo', distance_km: 1000 }] }
  const patches = []
  router({
    'GET /api/web/goals': response(200, { goals: [{ ...goal, event: mine }] }),
    'GET /api/web/events': response(200, { events: [] }),
    'PATCH /api/web/events/e1': (_u, init) => { patches.push(['event', JSON.parse(init.body)]); return response(200, mine) },
    'PATCH /api/web/goals/g1': (_u, init) => { patches.push(['goal', JSON.parse(init.body)]); return response(200, goal) },
  })
  const wrapper = mount(GoalsPanel, { props: { account: { csrf_token: 'csrf' } } })
  await flushPromises()
  expect(wrapper.text()).toContain('Largo (1000 km)')
  await wrapper.findAll('button').find((b) => b.text() === 'Editar').trigger('click')
  const distance = wrapper.find('input[aria-label="Distancia (km)"]')
  expect(distance.element.value).toBe('1000')
  await distance.setValue('100')
  await wrapper.find('#edit-target').setValue('time')
  await wrapper.find('input[aria-label="Valor de la meta editada"]').setValue('4:30')
  await wrapper.find('form.goal-edit').trigger('submit')
  await flushPromises()
  expect(patches[0]).toEqual(['event', expect.objectContaining({ courses: [{ name: 'Largo', distance_km: 100 }] })])
  expect(patches[1]).toEqual(['goal', { priority: 'A', course_name: 'Largo', target: { kind: 'time', value: '4:30' } }])
  expect(wrapper.text()).toContain('Objetivo actualizado.')
  wrapper.unmount()
})

test('event of someone else: only goal fields are editable', async () => {
  const patches = []
  router({
    'GET /api/web/goals': response(200, { goals: [goal] }),
    'GET /api/web/events': response(200, { events: [] }),
    'PATCH /api/web/goals/g1': (_u, init) => { patches.push(JSON.parse(init.body)); return response(200, goal) },
  })
  const wrapper = mount(GoalsPanel, { props: { account: { csrf_token: 'csrf' } } })
  await flushPromises()
  await wrapper.findAll('button').find((b) => b.text() === 'Editar').trigger('click')
  expect(wrapper.find('#edit-name').exists()).toBe(false)
  await wrapper.find('#edit-priority').setValue('B')
  await wrapper.find('form.goal-edit').trigger('submit')
  await flushPromises()
  expect(patches).toEqual([{ priority: 'B', course_name: 'Largo', target: { kind: 'finish' } }])
  wrapper.unmount()
})

test('edits own catalogue event without a goal (wrong distance)', async () => {
  const mine = { ...castellon, mine: true, courses: [{ name: 'Largo', distance_km: 1000 }] }
  const patches = []
  router({
    'GET /api/web/goals': response(200, { goals: [] }),
    'GET /api/web/events': response(200, { events: [mine] }),
    'PATCH /api/web/events/e1': (_u, init) => {
      patches.push(JSON.parse(init.body))
      return response(200, { ...mine, courses: [{ name: 'Largo', distance_km: 100 }] })
    },
  })
  const wrapper = mount(GoalsPanel, { props: { account: { csrf_token: 'csrf' } } })
  await flushPromises()
  await wrapper.findAll('button').find((b) => b.text() === 'Editar evento').trigger('click')
  expect(wrapper.find('#edit-priority').exists()).toBe(false)
  await wrapper.find('input[aria-label="Distancia (km)"]').setValue('100')
  await wrapper.find('form.goal-edit').trigger('submit')
  await flushPromises()
  expect(patches).toHaveLength(1)
  expect(patches[0].courses).toEqual([{ name: 'Largo', distance_km: 100 }])
  expect(wrapper.text()).toContain('Evento actualizado.')
  wrapper.unmount()
})

test('from the goal form, fixing the event returns to the goal form with the new distance', async () => {
  const mine = { ...castellon, mine: true, courses: [{ name: 'Largo', distance_km: 1000 }] }
  router({
    'GET /api/web/goals': response(200, { goals: [] }),
    'GET /api/web/events': response(200, { events: [mine] }),
    'PATCH /api/web/events/e1': response(200, { ...mine, courses: [{ name: 'Largo', distance_km: 100 }] }),
  })
  const wrapper = mount(GoalsPanel, { props: { account: { csrf_token: 'csrf' } } })
  await flushPromises()
  await wrapper.findAll('button').find((b) => b.text() === 'Elegir como objetivo').trigger('click')
  await wrapper.findAll('button').find((b) => b.text().includes('Editar el evento')).trigger('click')
  await wrapper.find('input[aria-label="Distancia (km)"]').setValue('100')
  await wrapper.find('form.goal-edit').trigger('submit')
  await flushPromises()
  expect(wrapper.find('#goal-priority').exists()).toBe(true)
  expect(wrapper.text()).toContain('Largo · 100 km')
  expect(wrapper.text()).not.toContain('1000 km')
  wrapper.unmount()
})

test('changing plan settings after a preview recomputes it and shows warnings', async () => {
  vi.useFakeTimers()
  const bodies = []
  const preview = {
    sessions: [],
    goal_plan: { ctl: 63, tsb: 8, readiness: 'normal', reasons: [], week_load_planned: 100, week_load_target: 130,
      warnings: ['Con 2 h por semana la carga máxima ronda 130 TSS'],
      macro: [{ week_start: '2026-12-14', phase: 'build', label: 'Construcción', target_load: 130, events: [] }] },
  }
  router({
    'GET /api/web/goals': response(200, { goals: [goal] }),
    'POST /api/web/goals/plan/preview': (_u, init) => { bodies.push(JSON.parse(init.body)); return response(200, { plan: preview }) },
  })
  const wrapper = mount(GoalsPanel, { props: { account: { csrf_token: 'csrf' } } })
  await flushPromises()
  await wrapper.findAll('button').find((b) => b.text() === 'Crear mi plan').trigger('click')
  await flushPromises()
  expect(wrapper.text()).toContain('Esta semana (')
  expect(wrapper.text()).toContain('la carga máxima ronda 130 TSS')
  await wrapper.find('#plan-hours').setValue('2')
  await vi.advanceTimersByTimeAsync(700)
  await flushPromises()
  expect(bodies).toHaveLength(2)
  expect(bodies[1].availability.weekly_hours).toBe(2)
  vi.useRealTimers()
  wrapper.unmount()
})

test('cycling plan: sends intensity mode and FTP, shows working FTP and course', async () => {
  const bodies = []
  const preview = {
    sessions: [],
    goal_plan: { ctl: 63, tsb: 3, readiness: 'normal', reasons: [], week_load_planned: 400, week_load_target: 450,
      warnings: ['Tu perfil dice 308 W y tu mejor 20 min de los últimos 90 días es 266 W.'],
      cycling: { intensity_mode: 'power', ftp: 253, ftp_source: 'best_20min',
        course: { distance_km: 100, elevation_m: 2700, race_minutes: 299 } },
      macro: [{ week_start: '2026-12-14', phase: 'build', label: 'Construcción', target_load: 450, events: [] }] },
  }
  router({
    'GET /api/web/goals': response(200, { goals: [goal] }),
    'POST /api/web/goals/plan/preview': (_u, init) => { bodies.push(JSON.parse(init.body)); return response(200, { plan: preview }) },
  })
  const wrapper = mount(GoalsPanel, { props: { account: { csrf_token: 'csrf' } } })
  await flushPromises()
  await wrapper.find('#plan-intensity').setValue('hr')
  await wrapper.find('#plan-ftp').setValue('260')
  await wrapper.findAll('button').find((b) => b.text() === 'Crear mi plan').trigger('click')
  await flushPromises()
  expect(bodies[0].intensity_mode).toBe('hr')
  expect(bodies[0].ftp).toBe(260)
  expect(wrapper.text()).toContain('FTP de trabajo 253 W (mejor 20 min × 0,95)')
  expect(wrapper.text()).toContain('recorrido 100 km, 2.700 m')
  expect(wrapper.text()).toContain('carrera ≈ 4 h 59')
  wrapper.unmount()
})

const marathon = {
  id: 'e9', name: 'Maratón de Valencia', sports: ['running'], start_date: '2027-12-05', city: 'Valencia',
  country: 'ES', courses: [{ name: 'Maratón', distance_km: 42.195 }], visibility: 'public', mine: false,
}
const runGoal = { ...goal, id: 'g9', course_name: 'Maratón', event: marathon }

test('running plan: sends threshold pace, limits and calibration, shows paces and the calibration offer', async () => {
  const bodies = []
  const preview = {
    sessions: [{ sequence: 0, date: '2026-12-22', title: 'Prueba de calibración: 30 min', duration_min: 55, description: 'Calienta 15 min' }],
    goal_plan: { ctl: 45, tsb: 0, readiness: 'normal', reasons: [], week_load_planned: 300, week_load_target: 320, warnings: [],
      running: { intensity_mode: 'pace', threshold_pace: '4:51', threshold_source: 'profile', pace_zones: { easy: '5:42–6:28' },
        course: { category: 'marathon', distance_km: 42.195 }, race_time: '3:40:00', race_pace: '5:13',
        calibration: { reason: 'stale', test: '30min', mode: 'provisional', suggested: true } },
      macro: [{ week_start: '2026-12-14', phase: 'base', label: 'Base', target_load: 320, events: [] }] },
  }
  router({
    'GET /api/web/goals': response(200, { goals: [runGoal] }),
    'POST /api/web/goals/plan/preview': (_u, init) => { bodies.push(JSON.parse(init.body)); return response(200, { plan: preview }) },
  })
  const wrapper = mount(GoalsPanel, { props: { account: { csrf_token: 'csrf' } } })
  await flushPromises()
  expect(wrapper.find('#plan-ftp').exists()).toBe(false)
  expect(wrapper.find('#plan-intensity').text()).toContain('Ritmo')
  await wrapper.find('#plan-intensity').setValue('pace')
  await wrapper.find('#plan-pace').setValue('4:51')
  await wrapper.find('#plan-run-days').setValue('4')
  await wrapper.findAll('button').find((b) => b.text() === 'Crear mi plan').trigger('click')
  await flushPromises()
  expect(bodies[0]).toMatchObject({ intensity_mode: 'pace', threshold_pace: '4:51', run_limits: { max_run_days: 4 } })
  expect(wrapper.text()).toContain('Maratón · intensidad por ritmo · ritmo umbral 4:51/km (perfil) · suave 5:42–6:28/km · carrera ≈ 3:40:00 a 5:13/km')
  expect(wrapper.text()).toContain('Calibra tus zonas')
  expect(wrapper.text()).toContain('Tus zonas tienen más de 6 meses.')
  await wrapper.findAll('button').find((b) => b.text() === 'Hacer primero la prueba').trigger('click')
  await wrapper.findAll('button').find((b) => b.text() === 'Crear mi plan').trigger('click')
  await flushPromises()
  expect(bodies.at(-1).calibration).toBe('first')
  wrapper.unmount()
})

test('calibration result is applied to the profile only after confirmation; pain is an adjustment reason', async () => {
  const patches = []
  router({
    'GET /api/web/goals': response(200, { goals: [runGoal] }),
    'GET /api/web/training-plan': response(200, { plan: { id: 'p1', end_date: '2999-01-01' } }),
    'GET /api/web/goals/calibration': response(200, { status: 'ready', date: '2026-12-17', title: 'Prueba de calibración: 30 min',
      test: '30min', result: { valid: true, threshold_pace: '5:00', previous_threshold_pace: '4:30', lactate_hr: 170, warnings: [] } }),
    'PATCH /api/web/profile': (_u, init) => { patches.push(JSON.parse(init.body)); return response(200, {}) },
  })
  const wrapper = mount(GoalsPanel, { props: { account: { csrf_token: 'csrf' } } })
  await flushPromises()
  expect(wrapper.text()).toContain('Ritmo umbral 5:00/km (antes 4:30/km) · pulso de umbral 170 lpm')
  expect(wrapper.find('#adjust-reason').text()).toContain('Tengo dolor al correr')
  await wrapper.findAll('button').find((b) => b.text() === 'Actualizar mi perfil').trigger('click')
  expect(patches).toHaveLength(0)
  await wrapper.findAll('button').find((b) => b.text() === 'Sí, actualizar perfil').trigger('click')
  await flushPromises()
  expect(patches).toEqual([{ running_threshold_pace: '5:00', lactate_hr: 170 }])
  expect(wrapper.text()).toContain('Perfil actualizado con tus zonas nuevas')
  wrapper.unmount()
})
