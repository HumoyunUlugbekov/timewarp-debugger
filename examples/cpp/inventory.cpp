#include <iostream>
#include <map>
#include <string>
#include <vector>

class Inventory {
public:
    void add(const std::string &name, int count) {
        stock[name] += count;
        total += count;
    }

    bool remove(const std::string &name, int count) {
        auto it = stock.find(name);
        if (it == stock.end() || it->second < count)
            return false;
        it->second -= count;
        total -= count;
        return true;
    }

    int total = 0;

private:
    std::map<std::string, int> stock;
};

int main() {
    Inventory inv;
    std::vector<int> counts = {3, 5, 2};
    inv.add("apple", counts[0]);
    inv.add("pear", counts[1]);
    inv.add("apple", counts[2]);
    bool ok = inv.remove("pear", 4);
    bool fail = inv.remove("plum", 1);
    std::cout << "total=" << inv.total << " ok=" << ok << " fail=" << fail << std::endl;
    return 0;
}
