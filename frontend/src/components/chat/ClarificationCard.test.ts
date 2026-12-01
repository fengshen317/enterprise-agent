import { mount } from '@vue/test-utils'
import { expect, it } from 'vitest'
import type { Clarification } from '../../api/chat'
import ClarificationCard from './ClarificationCard.vue'

const question: Clarification = {
  id: 'q1', question: '选哪个月份？', mode: 'single', options: ['三月', '四月'], status: 'pending',
  selected_options: [], answer_text: null,
}

it('单选用最后选中的一项提交，无需填写文字', async () => {
  const wrapper = mount(ClarificationCard, { props: { question } })
  const choices = wrapper.findAll<HTMLInputElement>('input[type=radio]')
  await choices[0]!.setValue()
  await choices[1]!.setValue()
  await wrapper.get('form').trigger('submit')
  expect(wrapper.emitted('answer')).toEqual([[{ question_id: 'q1', selected_options: ['四月'], text: '' }]])
})

it.each(['single', 'multiple', 'text'] as const)('%s 模式都能直接填文字提交', async mode => {
  const wrapper = mount(ClarificationCard, { props: { question: { ...question, mode } } })
  await wrapper.get('textarea').setValue(' 上半年 ')
  await wrapper.get('form').trigger('submit')
  expect(wrapper.emitted('answer')).toEqual([[{ question_id: 'q1', selected_options: [], text: '上半年' }]])
})
