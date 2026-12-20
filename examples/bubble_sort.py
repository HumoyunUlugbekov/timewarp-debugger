def bubble_sort(items):
    items = list(items)
    n = len(items)
    for end in range(n - 1, 0, -1):
        swapped = False
        for i in range(end):
            if items[i] > items[i + 1]:
                items[i], items[i + 1] = items[i + 1], items[i]
                swapped = True
        if not swapped:
            break
    return items


if __name__ == "__main__":
    result = bubble_sort([5, 2, 9, 1, 7, 3])
    print("sorted:", result)
