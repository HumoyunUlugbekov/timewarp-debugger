program BubbleSortDemo;

type
  TItems = array[1..6] of Integer;

procedure BubbleSort(var items: TItems);
var
  last, i, tmp: Integer;
  swapped: Boolean;
begin
  for last := 5 downto 1 do
  begin
    swapped := False;
    for i := 1 to last do
      if items[i] > items[i + 1] then
      begin
        tmp := items[i];
        items[i] := items[i + 1];
        items[i + 1] := tmp;
        swapped := True;
      end;
    if not swapped then Break;
  end;
end;

var
  data: TItems = (5, 2, 9, 1, 7, 3);
  k: Integer;
begin
  BubbleSort(data);
  for k := 1 to 6 do Write(data[k], ' ');
  WriteLn;
end.
