import { expect, test, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import WellnessDashboard from './WellnessDashboard.vue'

test('shows the empty state when metrics have only source metadata', () => {
  const wrapper = mount(WellnessDashboard, {
    props: { data: { date: '2026-09-22', steps: { source: 'zepp' }, sleep: { source: 'garmin' } } },
  })
  expect(wrapper.text()).toContain('No hay métricas disponibles')
  expect(wrapper.findAll('.wellness-card')).toHaveLength(0)
})

test('keeps a valid zero step count visible', () => {
  const wrapper = mount(WellnessDashboard, {
    props: { data: { date: '2026-09-22', steps: { source: 'zepp', value: 0 } } },
  })
  expect(wrapper.text()).not.toContain('No hay métricas disponibles')
  expect(wrapper.text()).toContain('Pasos')
})

test('shows the sleep window in Madrid regardless of browser timezone', () => {
  const DateTimeFormat = Intl.DateTimeFormat
  const formatter = vi.spyOn(Intl, 'DateTimeFormat').mockImplementation((locale, options = {}) =>
    new DateTimeFormat(locale, { timeZone: 'UTC', ...options }))
  try {
    const wrapper = mount(WellnessDashboard, {
      props: { data: { date: '2026-07-02', sleep: {
        source: 'zepp', total_minutes: 420,
        start: '2026-07-01T22:00:00Z', end: '2026-07-02T05:00:00Z',
      } } },
    })
    expect(wrapper.text()).toContain('00:00–07:00')
  } finally {
    formatter.mockRestore()
  }
})
