const questions: Record<string, string[]> = {
  qq_mail: ['帮我整理最近需要回复的邮件', '查找和本周例会有关的邮件'],
  ima: ['查找我最近记录的项目笔记', '总结我的知识库里关于产品方案的要点'],
  tavily_search: ['查找本周人工智能行业的公开报道并列出来源'],
  tmeet: ['查找我最近的会议并整理会议纪要'],
  tencent_news: ['整理今天值得关注的新闻并列出来源'],
  yangjibao: ['整理我的基金持仓情况'],
  rss: ['汇总我订阅的最新文章'],
}

export function connectorQuestions(key: string, name: string): string[] {
  return questions[key] ?? ['请介绍' + name + '提供的工具及其用法']
}

export function connectorChat(key: string, name: string, prompt = connectorQuestions(key, name)[0]): {
  path: string
  query: { plugin: string; prompt: string }
} {
  return { path: '/chat', query: { plugin: key, prompt } }
}
