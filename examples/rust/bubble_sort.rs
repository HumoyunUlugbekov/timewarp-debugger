fn bubble_sort(items: &mut Vec<i32>) {
    let n = items.len();
    for end in (1..n).rev() {
        let mut swapped = false;
        for i in 0..end {
            if items[i] > items[i + 1] {
                items.swap(i, i + 1);
                swapped = true;
            }
        }
        if !swapped {
            break;
        }
    }
}

fn main() {
    let mut data = vec![5, 2, 9, 1, 7, 3];
    bubble_sort(&mut data);
    println!("sorted: {:?}", data);
}
