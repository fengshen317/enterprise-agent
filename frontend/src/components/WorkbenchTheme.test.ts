import { mount } from '@vue/test-utils'
import { expect, it } from 'vitest'
import WorkbenchTheme from './WorkbenchTheme.vue'

it('审批弹窗和工作台共享主题，并保存用户选择', async () => {
  const header = mount(WorkbenchTheme)
  const dialog = mount(WorkbenchTheme)
  const initial = header.text()
  await dialog.get('button').trigger('click')
  expect(header.text()).not.toBe(initial)
  expect(header.text()).toBe(dialog.text())
  expect(localStorage.getItem('sequence.workbench.theme')).toBe(document.documentElement.dataset.theme)
  await header.get('button').trigger('click')
  expect(dialog.text()).toBe(initial)
  header.unmount()
  dialog.unmount()
})
