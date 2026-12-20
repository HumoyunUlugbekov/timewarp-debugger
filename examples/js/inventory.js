function bubbleSort(items) {
  const a = items.slice();
  for (let end = a.length - 1; end > 0; end--) {
    let swapped = false;
    for (let i = 0; i < end; i++) {
      if (a[i] > a[i + 1]) {
        [a[i], a[i + 1]] = [a[i + 1], a[i]];
        swapped = true;
      }
    }
    if (!swapped) break;
  }
  return a;
}

function fact(n) {
  return n <= 1 ? 1 : n * fact(n - 1);
}

const stock = { apples: 3, pears: 5 };
const sorted = bubbleSort([5, 2, 9, 1, 7, 3]);
stock.apples += fact(4);
console.log("sorted:", sorted, "stock:", stock);
