package main

import "fmt"

func bubbleSort(items []int) []int {
	n := len(items)
	for end := n - 1; end > 0; end-- {
		swapped := false
		for i := 0; i < end; i++ {
			if items[i] > items[i+1] {
				items[i], items[i+1] = items[i+1], items[i]
				swapped = true
			}
		}
		if !swapped {
			break
		}
	}
	return items
}

func main() {
	result := bubbleSort([]int{5, 2, 9, 1, 7, 3})
	fmt.Println("sorted:", result)
}
