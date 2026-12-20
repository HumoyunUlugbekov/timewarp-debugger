def bubble_sort(items)
  a = items.dup
  (a.length - 1).downto(1) do |last|
    swapped = false
    last.times do |i|
      if a[i] > a[i + 1]
        a[i], a[i + 1] = a[i + 1], a[i]
        swapped = true
      end
    end
    break unless swapped
  end
  a
end

stock = { apples: 3, pears: 5 }
sorted = bubble_sort([5, 2, 9, 1, 7, 3])
stock[:apples] += sorted.first
puts "sorted: #{sorted.inspect} stock: #{stock.inspect}"
