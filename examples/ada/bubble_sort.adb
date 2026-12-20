with Ada.Text_IO; use Ada.Text_IO;
with Ada.Integer_Text_IO; use Ada.Integer_Text_IO;

procedure Bubble_Sort is
   type Items is array (1 .. 6) of Integer;

   procedure Sort (Data : in out Items) is
      Tmp     : Integer;
      Swapped : Boolean;
   begin
      for Last in reverse 1 .. 5 loop
         Swapped := False;
         for I in 1 .. Last loop
            if Data (I) > Data (I + 1) then
               Tmp := Data (I);
               Data (I) := Data (I + 1);
               Data (I + 1) := Tmp;
               Swapped := True;
            end if;
         end loop;
         exit when not Swapped;
      end loop;
   end Sort;

   Numbers : Items := (5, 2, 9, 1, 7, 3);
begin
   Sort (Numbers);
   for N of Numbers loop
      Put (N, Width => 2);
   end loop;
   New_Line;
end Bubble_Sort;
