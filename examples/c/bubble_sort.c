#include <stdio.h>

static void bubble_sort(int *items, int n) {
    for (int end = n - 1; end > 0; end--) {
        int swapped = 0;
        for (int i = 0; i < end; i++) {
            if (items[i] > items[i + 1]) {
                int tmp = items[i];
                items[i] = items[i + 1];
                items[i + 1] = tmp;
                swapped = 1;
            }
        }
        if (!swapped)
            break;
    }
}

int main(void) {
    int items[] = {5, 2, 9, 1, 7, 3};
    bubble_sort(items, 6);
    for (int k = 0; k < 6; k++)
        printf("%d ", items[k]);
    printf("\n");
    return 0;
}
