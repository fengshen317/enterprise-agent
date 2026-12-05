// executeScript 会序列化函数，因此页面识别和校验逻辑都保留在函数内。
export function previewActiveForm(expectedUrl, fields, limits, automatic = false) {
  if (location.href !== expectedUrl || !['http:', 'https:'].includes(location.protocol)) {
    return { error: '当前页面已切换，请在目标页面重新打开扩展。' }
  }

  const normalize = (text) => text.replace(/\s+/gu, ' ').trim()
  const hidden = '[hidden],[aria-hidden="true" i],[inert]'
  const blocked = '[aria-disabled="true" i],[aria-readonly="true" i]'
  const textInputs = new Set([
    'text', 'search', 'email', 'tel', 'url', 'number', 'date', 'month', 'week', 'time', 'datetime-local',
  ])
  const metadata = ['autocomplete', 'name', 'id', 'placeholder', 'title', 'aria-label']
  const sensitive = /(?:密[码鑰钥]|口令|验证(?:码|碼)|令牌|安全码|信用卡|银行卡|社保|身份证|支付|用户名|登录名|账号|(?:^|[\s_.-])(?:password|passwd|passcode|pwd|pin|otp|totp|mfa|2fa|secret|token|authorization|username|credentials?|cvc|cvv|ssn|webauthn)(?=$|[\s_.-])|(?:one[\s_.-]*time|api[\s_.-]*key|security[\s_.-]*code|verification[\s_.-]*code|user[\s_.-]*name|credit[\s_.-]*card|card[\s_.-]*number|cc-))/iu

  function isVisible(control) {
    if (![...control.getClientRects()].some((rect) => rect.width > 0 && rect.height > 0)) return false
    for (let element = control; element; element = element.parentElement) {
      const style = getComputedStyle(element)
      const rect = /^rect\((-?[\d.]+)px, (-?[\d.]+)px, (-?[\d.]+)px, (-?[\d.]+)px\)$/u.exec(style.clip)
      const emptyClip = rect && (Number(rect[2]) <= Number(rect[4]) || Number(rect[3]) <= Number(rect[1]))
      if (element.matches(hidden) || style.display === 'none' || style.visibility !== 'visible'
        || Number(style.opacity) <= 0 || style.contentVisibility === 'hidden'
        || emptyClip || /^(?:inset\((?:50|100)%|circle\(0px)/u.test(style.clipPath)) return false
    }
    return true
  }

  // 同一地址也可能呈现登录页，自动任务遇到可见密码控件时等待手工操作。
  if (automatic && [...document.querySelectorAll('input[type="password"]')].some(isVisible)) {
    return { error: '请登录目标网站后手动执行。' }
  }

  function isHiddenForName(element) {
    const style = getComputedStyle(element)
    return element.matches(hidden) || style.display === 'none' || style.visibility !== 'visible'
      || style.contentVisibility === 'hidden'
  }

  function hiddenBetween(element, end) {
    for (let ancestor = element; ancestor !== end; ancestor = ancestor.parentElement) {
      if (isHiddenForName(ancestor)) return true
    }
    return false
  }

  function labelText(label, explicitlyReferenced) {
    // 显式关联的屏幕阅读标签可以隐藏，普通可见标签中的隐藏内容不计入名称。
    const allowHiddenText = hiddenBetween(label, null)
    if (allowHiddenText && !explicitlyReferenced) return ''
    if (explicitlyReferenced) {
      const ariaLabel = normalize(label.getAttribute('aria-label') ?? '')
      if (ariaLabel) return ariaLabel
    }
    const walker = document.createTreeWalker(label, NodeFilter.SHOW_TEXT)
    let text = ''
    let node
    while ((node = walker.nextNode())) {
      // 包裹式标签内可能有 textarea 默认内容或 select 选项，只匹配标签文字。
      if (!node.parentElement.closest('input,textarea,select,button,[contenteditable],script,style,template')
        && (allowHiddenText || !hiddenBetween(node.parentElement, label.parentElement))) {
        text += node.data
      }
    }
    return normalize(text)
  }

  function controlNames(control) {
    const reference = normalize(control.getAttribute('aria-labelledby') ?? '')
    const referencedName = reference.split(' ')
      .map((id) => document.getElementById(id)).filter(Boolean)
      .map((label) => labelText(label, true)).filter(Boolean).join(' ')
    const ariaLabel = normalize(control.getAttribute('aria-label') ?? '')
    const nativeLabel = [...(control.labels ?? [])]
      .map((label) => labelText(label, false)).filter(Boolean).join(' ')
    const names = [referencedName, ariaLabel, nativeLabel, normalize(control.title)]
    return { name: names.find(Boolean), names }
  }

  function isEligible(control) {
    if (control.matches(':disabled,[readonly]') || control.closest(blocked) || !isVisible(control)) return false
    if (control.tagName === 'INPUT') {
      return textInputs.has(control.type) && !control.hasAttribute('list')
    }
    return control.tagName === 'TEXTAREA' || !control.multiple
  }

  function isSensitive(control, names) {
    const hints = [...metadata.map((attribute) => control.getAttribute(attribute) ?? ''), ...names]
    return hints.some((hint) => sensitive.test(hint.replace(/([a-z])([A-Z])/gu, '$1 $2')))
  }

  function isValidValue(control, value) {
    if (control.tagName === 'SELECT') {
      const options = [...control.options].filter((option) => option.value === value
        && !option.closest('option:disabled,optgroup[disabled]') && !option.closest(hidden))
      return options.length === 1 && !(control.required && !value)
    }

    if ((control.maxLength >= 0 && value.length > control.maxLength)
      || (control.minLength >= 0 && value.length > 0 && value.length < control.minLength)) return false

    // 使用无脚本的独立文档，借助浏览器约束验证且完全避开网页控件及表单事件。
    const probe = document.implementation.createHTMLDocument().createElement(control.localName)
    for (const attribute of ['type', 'required', 'pattern', 'min', 'max', 'step', 'multiple']) {
      const setting = control.getAttribute(attribute)
      if (setting !== null) probe.setAttribute(attribute, setting)
    }
    probe.value = value
    return probe.value === value && probe.validity.valid
  }

  const candidates = [...document.querySelectorAll('input,textarea,select')]
    .filter(isEligible)
    .map((control) => ({ control, ...controlNames(control) }))
    .filter(({ control, name, names }) => name && !isSensitive(control, names))
  const matched = new Set()
  for (const { label, value } of fields) {
    const matches = candidates.filter(({ name }) => name === normalize(label))
    if (matches.length !== 1 || matched.has(matches[0].control)) {
      return { error: '无法唯一匹配可安全预览的可见字段，请核对字段名。' }
    }
    const [{ control }] = matches
    if (!isValidValue(control, value)) {
      return { error: '拟填写的值不符合页面字段约束，请在序列问答中调整后重试。' }
    }
    matched.add(control)
  }

  const title = [...normalize(document.title)].slice(0, limits.titleCharacters).join('')
  return { preview: { title, fields: fields.map(({ label, value }) => ({ label, value })) } }
}
