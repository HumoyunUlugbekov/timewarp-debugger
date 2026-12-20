def average(values):
    total = 0
    for v in values:
        total += v
    return total / len(values)


print(average([4, 8, 15]))
print(average([]))  # ZeroDivisionError: step back to see how it got here
