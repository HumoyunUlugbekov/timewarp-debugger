#include <stdio.h>
#include <stdlib.h>

struct node {
    int value;
    struct node *next;
};

static struct node *push(struct node *head, int value) {
    struct node *n = malloc(sizeof *n);
    n->value = value;
    n->next = head;
    return n;
}

static int sum(struct node *head) {
    if (head == NULL)
        return 0;
    return head->value + sum(head->next);
}

int main(void) {
    struct node *list = NULL;
    for (int i = 1; i <= 4; i++)
        list = push(list, i * 10);
    int total = sum(list);
    printf("total=%d\n", total);
    while (list) {
        struct node *next = list->next;
        free(list);
        list = next;
    }
    return 0;
}
