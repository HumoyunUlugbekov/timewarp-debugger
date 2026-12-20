def fib(n):
    if n < 2:
        return n
    return fib(n - 1) + fib(n - 2)


for k in range(6):
    print(k, fib(k))
