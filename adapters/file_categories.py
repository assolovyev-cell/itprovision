"""Общая выборка категорий файловых поставщиков.

Пустой запрос — весь файл; непустой — категории и их предки.
Это не правила отбора категорий для публикации.
"""


def selected_file_categories(categories, category_ids):
    requested = set(category_ids or ())
    if not requested:
        return None
    parents = {category.external_id: category.parent_external_id
               for category in categories}
    allowed = set(requested)
    pending = list(requested)
    while pending:
        parent = parents.get(pending.pop())
        if parent is not None and parent not in allowed:
            allowed.add(parent)
            pending.append(parent)
    return allowed
