import { afterEach, expect, test, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ProfilePanel from './ProfilePanel.vue'

const response = (status, data) => ({ ok: status >= 200 && status < 300, status, json: async () => data })
const base = {
  profile: { name: 'Carlos', ftp: 281, weight_kg: 71.5, age: 38, sex: 'hombre' },
  email: 'me@example.test',
  device_values: { ftp: { value: 329, source: 'garmin' } },
  lab_tests: [{ id: 't1', status: 'pending', name: 'prueba.pdf', origin: 'web', created_at: '2026-12-17T10:00:00Z',
    profile_update: { vt1_hr: 142, vt2_hr: 168 }, notes: ['VT1 y VT2 detectados'] }],
  platforms: [
    { id: 'garmin', label: 'Garmin Connect', offers: 'Actividades', status: 'connected', last_success_at: '2026-12-17T20:00:00Z', data: ['activities'], priority: 1 },
    { id: 'strava', label: 'Strava', offers: 'Resumen', status: 'not_connected', last_success_at: null, data: [], priority: null },
  ],
  upcoming_platforms: [{ id: 'coros', label: 'COROS', offers: 'Actividades' }, { id: 'suunto', label: 'Suunto', offers: 'Actividades' }],
}

afterEach(() => vi.restoreAllMocks())

function router(routes) {
  return vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, init = {}) => {
    const key = `${init.method || 'GET'} ${String(url)}`
    const handler = routes[key]
    if (!handler) throw new Error(`unexpected ${key}`)
    return typeof handler === 'function' ? handler(url, init) : handler
  })
}

test('shows profile data, watch values, effort tests and platforms', async () => {
  router({ 'GET /api/web/profile': response(200, base) })
  const wrapper = mount(ProfilePanel, { props: { account: { csrf_token: 'csrf' } } })
  await flushPromises()
  const text = wrapper.text()
  expect(text).toContain('Carlos')
  expect(text).toContain('3.93 W/kg')
  expect(text).toContain('Garmin: 329')
  expect(text).toContain('Por revisar')
  expect(text).toContain('Garmin Connect')
  expect(text).toContain('Conectada')
  expect(text).toContain('Sin conectar')
  expect(text).toContain('COROS')
  expect(text).toContain('Suunto')
  expect(text).toContain('Próximamente')
  expect(text).toContain('Faltan: altura, fc máxima, fc en reposo')
})

test('edits personal data sending only the changes', async () => {
  const fetch = router({
    'GET /api/web/profile': response(200, base),
    'PATCH /api/web/profile': (url, init) => response(200, { ...base, profile: { ...base.profile, ...JSON.parse(init.body) } }),
  })
  const wrapper = mount(ProfilePanel, { props: { account: { csrf_token: 'csrf' } } })
  await flushPromises()
  await wrapper.findAll('button').find((b) => b.text() === 'Editar').trigger('click')
  await wrapper.find('#pf-weight_kg').setValue('70.2')
  await wrapper.find('#pf-height_cm').setValue('178')
  await wrapper.find('form.profile-form').trigger('submit')
  await flushPromises()
  const [, init] = fetch.mock.calls.find(([, i]) => i?.method === 'PATCH')
  expect(JSON.parse(init.body)).toEqual({ height_cm: 178, weight_kg: 70.2 })
  expect(init.headers['X-CSRF-Token']).toBe('csrf')
  expect(wrapper.text()).toContain('Perfil guardado')
})

test('uploads an effort test and applies corrected values', async () => {
  const uploaded = { id: 't2', status: 'pending', name: 'nueva.docx', origin: 'web', created_at: '2026-12-17T21:00:00Z',
    profile_update: { max_hr: 188 }, notes: [] }
  const fetch = router({
    'GET /api/web/profile': response(200, { ...base, lab_tests: [] }),
    'POST /api/web/profile/lab-tests': response(200, { lab_test: uploaded }),
    'POST /api/web/profile/lab-tests/t2/apply': (url, init) => response(200, {
      ...base, profile: { ...base.profile, max_hr: JSON.parse(init.body).values.max_hr }, lab_tests: [{ ...uploaded, status: 'applied' }],
    }),
  })
  const wrapper = mount(ProfilePanel, { props: { account: { csrf_token: 'csrf' } } })
  await flushPromises()
  const file = new File(['x'], 'nueva.docx', { type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' })
  const input = wrapper.find('input[type=file]')
  Object.defineProperty(input.element, 'files', { value: [file] })
  await input.trigger('change')
  await flushPromises()
  const [, upload] = fetch.mock.calls.find(([url]) => url === '/api/web/profile/lab-tests')
  expect(upload.headers['X-File-Name']).toBe('nueva.docx')
  expect(upload.body).toBe(file)
  expect(wrapper.text()).toContain('Prueba leída')
  await wrapper.find('.profile-test-values input').setValue('190')
  await wrapper.findAll('button').find((b) => b.text() === 'Aplicar a mi perfil').trigger('click')
  await flushPromises()
  const [, apply] = fetch.mock.calls.find(([url]) => String(url).endsWith('/apply'))
  expect(JSON.parse(apply.body)).toEqual({ values: { max_hr: 190 } })
  expect(wrapper.text()).toContain('Aplicada')
})

test('rejects unsupported files without calling the server', async () => {
  const fetch = router({ 'GET /api/web/profile': response(200, base) })
  const wrapper = mount(ProfilePanel, { props: { account: { csrf_token: 'csrf' } } })
  await flushPromises()
  const input = wrapper.find('input[type=file]')
  Object.defineProperty(input.element, 'files', { value: [new File(['x'], 'foto.jpg')] })
  await input.trigger('change')
  await flushPromises()
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(wrapper.text()).toContain('PDF o DOCX')
})

test('adds the name from the header', async () => {
  const fetch = router({
    'GET /api/web/profile': response(200, { ...base, profile: { age: 37, sex: 'hombre' } }),
    'PATCH /api/web/profile': (url, init) => response(200, { ...base, profile: { age: 37, sex: 'hombre', ...JSON.parse(init.body) } }),
  })
  const wrapper = mount(ProfilePanel, { props: { account: { csrf_token: 'csrf' } }, attachTo: document.body })
  await flushPromises()
  await wrapper.find('.profile-name-add').trigger('click')
  await flushPromises()
  expect(document.activeElement.id).toBe('pf-name')
  await wrapper.find('#pf-name').setValue('Carlos Llorente')
  await wrapper.find('form.profile-form').trigger('submit')
  await flushPromises()
  const [, init] = fetch.mock.calls.find(([, i]) => i?.method === 'PATCH')
  expect(JSON.parse(init.body)).toEqual({ name: 'Carlos Llorente' })
  expect(wrapper.find('#profile-personal').text()).toBe('Carlos Llorente')
  wrapper.unmount()
})
