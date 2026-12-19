import { afterEach, expect, test, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import StrengthSession from './StrengthSession.vue'
import StrengthProfileSection from './StrengthProfileSection.vue'

const response = (status, data) => ({ ok: status >= 200 && status < 300, status, json: async () => data })
const session = {
  id: 'ps-1', date: '2026-12-19', title: 'Fuerza · prensa y gemelo', recommended: true,
  strength: {
    exercises: [
      { id: 'prensa', name: 'Prensa', role: 'main', sets: 3, reps: [4, 6], rir: [2, 3], rest_s: 150, load: 100, per_hand: false,
        load_text: '100 kg', technique: 'Pies a la anchura de la cadera.' },
      { id: 'plancha', name: 'Plancha frontal', role: 'core', sets: 2, hold_s: 30, rir: [2, 3], rest_s: 45, load_text: 'peso corporal' },
    ],
    omitted: ['Sin saltos esta semana: sin experiencia con saltos.'], reduction: null,
  },
}

afterEach(() => vi.restoreAllMocks())

test('shows the exercises, why something was left out and logs only what is confirmed', async () => {
  const fetch = vi.spyOn(globalThis, 'fetch').mockResolvedValue(response(200, { session: { id: 'log-1', entries: [{}] } }))
  const wrapper = mount(StrengthSession, { props: { session, canLog: true, account: { csrf_token: 'c' } } })
  const text = wrapper.text()
  expect(text).toContain('Prensa')
  expect(text).toContain('3 × 4–6')
  expect(text).toContain('100 kg')
  expect(text).toContain('2:30')
  expect(text).toContain('Sin saltos esta semana')
  expect(text).toContain('Recomendada')
  await wrapper.find('button.secondary-button').trigger('click')
  const rir = wrapper.findAll('input[placeholder="RIR"]')
  await rir[0].setValue('3'); await rir[1].setValue('2'); await rir[2].setValue('1')
  await wrapper.findAll('fieldset.strength-log-row input[type="checkbox"]')[4].setValue(false) // skip the plank
  await wrapper.find('form').trigger('submit')
  await flushPromises()
  const [url, init] = fetch.mock.calls[0]
  expect(url).toBe('/api/web/strength/sessions')
  const body = JSON.parse(init.body)
  expect(body.plan_session_id).toBe('ps-1')
  expect(body.entries).toEqual([{ variant_id: 'prensa', reps: [6, 6, 6], mastered: false, tolerated: true, weight_kg: 100,
    per_hand: false, rir_sets: [3, 2, 1] }])
  expect(wrapper.emitted('logged')[0][0].id).toBe('log-1')
})

test('asks the two questions once logged', async () => {
  const fetch = vi.spyOn(globalThis, 'fetch').mockResolvedValue(response(200, { session: {} }))
  const wrapper = mount(StrengthSession, { props: { session, logged: { id: 'log-1', entries: [{}] }, account: {} } })
  expect(wrapper.text()).toContain('agujetas')
  await wrapper.findAll('button.chip-button')[2].trigger('click')
  await flushPromises()
  expect(fetch.mock.calls[0][0]).toBe('/api/web/strength/sessions/log-1/feedback')
  expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({ legs_heavy_key: true })
})

test('strength profile saves only plain choices and leaves unknown as unknown', async () => {
  const wrapper = mount(StrengthProfileSection, { props: { profile: {} } })
  expect(wrapper.text()).toContain('Sin indicar')
  await wrapper.find('button.secondary-button').trigger('click')
  await wrapper.find('#sf-load').setValue('algo')
  await wrapper.find('input[value="mancuernas"]').setValue(true)
  await wrapper.find('#sf-dumbbells').setValue('8, 10,12')
  await wrapper.find('form').trigger('submit')
  const update = wrapper.emitted('save')[0][0]
  expect(update.strength_load_experience).toBe('algo')
  expect(update.strength_jump_experience).toBe(null)
  expect(update.strength_equipment).toEqual(['mancuernas'])
  expect(update.strength_dumbbells_kg).toEqual([8, 10, 12])
  expect(update.strength_session_minutes).toBe(30)
})

test('opens the technique card of an exercise and closes it with Escape', async () => {
  const wrapper = mount(StrengthSession, { props: { session }, attachTo: document.body })
  await wrapper.find('button.strength-how').trigger('click')
  const dialog = wrapper.find('[role="dialog"]')
  expect(dialog.exists()).toBe(true)
  expect(dialog.text()).toContain('Inicio')
  expect(dialog.text()).toContain('Final')
  expect(dialog.text()).toContain('Evita:')
  expect(dialog.findAll('.exercise-guide-keys li')).toHaveLength(3)
  expect(dialog.findAll('svg')).toHaveLength(2)
  document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
  await wrapper.vm.$nextTick()
  expect(wrapper.find('[role="dialog"]').exists()).toBe(false)
  wrapper.unmount()
})
