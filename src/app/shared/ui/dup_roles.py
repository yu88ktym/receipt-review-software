"""重複（親子）関係の表示用ヘルパー。PySide6 に依存しない。"""
from __future__ import annotations

from app.shared.models.types import ImageMeta


def build_dup_maps(
    items: list[ImageMeta],
) -> tuple[dict[str, str], dict[str, list[str]]]:
    """アイテムリストから親子マッピングを構築する。

    Returns:
        (child_to_parent, parent_to_children)
        child_to_parent:    {child_image_id: parent_image_id}
        parent_to_children: {parent_image_id: [child_image_id, ...]}
    """
    child_to_parent: dict[str, str] = {}
    parent_to_children: dict[str, list[str]] = {}
    for item in items:
        dup_of = item.get("duplicate_of")
        if dup_of:
            child_id = str(item["image_id"])
            parent_id = str(dup_of)
            child_to_parent[child_id] = parent_id
            parent_to_children.setdefault(parent_id, []).append(child_id)
    return child_to_parent, parent_to_children


def dup_role_key(
    item: ImageMeta,
    child_to_parent: dict[str, str],
    parent_to_children: dict[str, list[str]],
) -> str | None:
    """タイルに付与する dup_role キー（"parent" / "child" / None）を返す。"""
    iid = str(item.get("image_id") or "")
    if iid in parent_to_children:
        return "parent"
    if iid in child_to_parent:
        return "child"
    return None


def dup_role_label(
    item: ImageMeta,
    child_to_parent: dict[str, str],
    parent_to_children: dict[str, list[str]],
) -> str:
    """テーブルの「親子」セルに表示するラベル文字列を返す。"""
    iid = str(item.get("image_id") or "")
    if iid in parent_to_children:
        return f"👑 親（子{len(parent_to_children[iid])}枚）"
    if iid in child_to_parent:
        return "🔗 子"
    return "—"
