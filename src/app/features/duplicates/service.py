"""重複（親子）関係の設定・解除・逆転。PySide6 に依存しない。"""
from __future__ import annotations

from typing import Protocol

from app.shared.models.types import ReverseParentResponse, SetDuplicateResponse, UnsetDuplicateResponse


class DuplicatesClient(Protocol):
    def set_duplicate(self, image_id: str, parent_image_id: str) -> SetDuplicateResponse: ...

    def unset_duplicate(self, image_id: str, parent_image_id: str) -> UnsetDuplicateResponse: ...

    def reverse_parent(self, old_parent_id: str, new_parent_id: str) -> ReverseParentResponse: ...


def plan_unset(
    image_id: str,
    parent_children: dict[str, list[str]],
    child_parent: dict[str, str],
) -> list[tuple[str, str]]:
    """解除する (子, 親) の組を返す。親を指定した場合はその子をすべて解除する。"""
    if image_id in parent_children:
        return [(child_id, image_id) for child_id in parent_children[image_id]]
    if image_id in child_parent:
        return [(image_id, child_parent[image_id])]
    return []


class DuplicatesService:
    def __init__(self, client: DuplicatesClient) -> None:
        self._client = client

    def set_duplicate(self, child_id: str, parent_id: str) -> SetDuplicateResponse:
        return self._client.set_duplicate(child_id, parent_id)

    def reverse_parent(self, old_parent_id: str, new_parent_id: str) -> ReverseParentResponse:
        return self._client.reverse_parent(old_parent_id, new_parent_id)

    def unset(self, pairs: list[tuple[str, str]]) -> int:
        """(子, 親) の組を順に解除し、解除した件数を返す。途中で失敗したら例外を送出する。"""
        done = 0
        for child_id, parent_id in pairs:
            self._client.unset_duplicate(child_id, parent_id)
            done += 1
        return done
