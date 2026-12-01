from purchases.models import ExpenseCategory


def expense_category_filters(request):
    categories = list(ExpenseCategory.objects.order_by("code"))
    category_id = request.GET.get("category")
    selected_category = next((c for c in categories if str(c.pk) == category_id), None)
    clear_query = request.GET.copy()
    clear_query.pop("category", None)
    return {
        "categories": categories,
        "selected_category": selected_category,
        "clear_category_query": clear_query.urlencode(),
    }
