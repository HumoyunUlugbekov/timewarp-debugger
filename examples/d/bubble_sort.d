import std.stdio;

int[] bubbleSort(int[] items) {
    auto a = items.dup;
    for (size_t last = a.length - 1; last > 0; last--) {
        bool swapped = false;
        for (size_t i = 0; i < last; i++) {
            if (a[i] > a[i + 1]) {
                auto tmp = a[i];
                a[i] = a[i + 1];
                a[i + 1] = tmp;
                swapped = true;
            }
        }
        if (!swapped) break;
    }
    return a;
}

void main() {
    auto sorted = bubbleSort([5, 2, 9, 1, 7, 3]);
    writeln("sorted: ", sorted);
}
