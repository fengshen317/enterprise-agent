(elements, { controlsSelector, optionLimit, valueLimit }) => {
  const textTypes = new Set(["text", "search", "email", "tel", "url"]);
  const credentialTokens = new Set(["current-password", "new-password", "one-time-code", "webauthn"]);

  function isVisibleControl(element) {
    if (element.matches(":disabled, [readonly], [aria-readonly='true' i]")) return false;
    if (element.closest("[inert], [aria-hidden='true' i], [aria-disabled='true' i]")) return false;
    const box = element.getBoundingClientRect();
    return box.width > 0 && box.height > 0
      && element.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
  }

  function canPreview(element) {
    const tokens = (element.getAttribute("autocomplete") ?? "").toLowerCase().split(/\s+/u);
    if (tokens.some(token => credentialTokens.has(token) || token.startsWith("cc-"))) return false;
    if (element instanceof HTMLSelectElement) return !element.multiple;
    if (element instanceof HTMLTextAreaElement) return true;
    return element instanceof HTMLInputElement && textTypes.has(element.type);
  }

  function isUsableOption(option) {
    const group = option.parentElement?.closest("optgroup");
    if (option.disabled || group?.disabled || option.closest("[hidden]")) return false;
    const optionStyle = getComputedStyle(option);
    return optionStyle.visibility === "visible" && optionStyle.display !== "none"
      && (!group || getComputedStyle(group).display !== "none");
  }

  const visible = elements.filter(isVisibleControl);
  if (visible.length !== 1 || !canPreview(visible[0])) return null;
  const control = visible[0];
  const index = Array.prototype.indexOf.call(document.querySelectorAll(controlsSelector), control);
  if (index < 0) return null;
  if (!(control instanceof HTMLSelectElement)) {
    const kind = control instanceof HTMLTextAreaElement ? "textarea" : control.type;
    return { index, kind, max_length: control.maxLength, options: [] };
  }

  if (control.options.length > optionLimit) return null;
  // 仅读取选项元数据，候选预览值只由运行器比较，站点脚本无法从输入事件读取它。
  const options = Array.from(control.options)
    .filter(isUsableOption)
    .map(option => ({
      label: option.label.length <= valueLimit ? option.label : null,
      value: option.value.length <= valueLimit ? option.value : null,
    }));
  return { index, kind: "select", max_length: -1, options };
}
