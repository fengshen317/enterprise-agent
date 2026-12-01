"""从扩展连接器结果中提取不含内容的执行摘要。"""


def connector_result_audit(result: object) -> dict[str, object]:
    """记录返回值形态，只有顶层列表的数量可以直接确定。

    Args:
        result: 适配器返回的对象。

    Returns:
        可写入问答审计的结果类型及顶层列表长度。
    """
    if isinstance(result, list):
        return {"result_kind": "list", "returned_count": len(result)}
    if isinstance(result, dict):
        return {"result_kind": "object"}
    if isinstance(result, str):
        return {"result_kind": "text" if result.strip() else "empty"}
    return {"result_kind": "empty" if result is None else "value"}
