import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

public class Inventory {
    private final Map<String, Integer> stock = new HashMap<>();

    void add(String name, int count) {
        stock.merge(name, count, Integer::sum);
    }

    static int[] bubbleSort(int[] items) {
        int[] a = items.clone();
        for (int last = a.length - 1; last > 0; last--) {
            boolean swapped = false;
            for (int i = 0; i < last; i++) {
                if (a[i] > a[i + 1]) {
                    int tmp = a[i];
                    a[i] = a[i + 1];
                    a[i + 1] = tmp;
                    swapped = true;
                }
            }
            if (!swapped) break;
        }
        return a;
    }

    public static void main(String[] args) {
        Inventory inv = new Inventory();
        inv.add("apple", 3);
        inv.add("pear", 5);
        inv.add("apple", 2);
        List<Integer> sizes = new ArrayList<>();
        sizes.add(inv.stock.get("apple"));
        sizes.add(inv.stock.get("pear"));
        int[] sorted = bubbleSort(new int[] {5, 2, 9, 1, 7, 3});
        System.out.println("stock=" + inv.stock + " sizes=" + sizes + " sorted=" + java.util.Arrays.toString(sorted));
    }
}
