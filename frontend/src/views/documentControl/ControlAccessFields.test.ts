import { mount } from '@vue/test-utils'
import { expect, it } from 'vitest'
import ControlAccessFields from './ControlAccessFields.vue'

it('保留已有管理授权，显式勾选才预选全部角色，可撤销或排除文控员', async () => {
  const view = mount(ControlAccessFields, { props: {
    subjects: { users: [{ user_id: 'a', display_name: '甲' }], groups: [] },
    modelValue: { visibility: 'restricted', revision: 1, grants: [
      { subject_type: 'user', subject_id: 'a', roles: ['manager'] },
    ] },
  } })
  await view.get('.control-access__grants button').trigger('click')
  const manager = view.get('input[value="manager"]')
  const selected = () => view.findAll('input[type="checkbox"]:checked').map(item => item.attributes('value'))
  expect(selected()).toEqual(['manager'])
  await manager.setValue(false)
  await manager.setValue(true)
  expect(selected()).toHaveLength(6)
  await manager.setValue(false)
  expect(selected()).toEqual([])
  await manager.setValue(true)
  await view.get('input[value="publisher"]').setValue(false)
  expect(selected()).not.toContain('publisher')
  expect(selected()).toContain('manager')
  view.unmount()
})
