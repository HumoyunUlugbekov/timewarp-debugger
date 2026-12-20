subroutine bubble_sort(items, n)
  integer, intent(inout) :: items(n)
  integer, intent(in) :: n
  integer :: last, i, tmp
  logical :: swapped
  do last = n - 1, 1, -1
    swapped = .false.
    do i = 1, last
      if (items(i) > items(i + 1)) then
        tmp = items(i)
        items(i) = items(i + 1)
        items(i + 1) = tmp
        swapped = .true.
      end if
    end do
    if (.not. swapped) exit
  end do
end subroutine bubble_sort

program main
  integer :: data(6) = [5, 2, 9, 1, 7, 3]
  call bubble_sort(data, 6)
  print *, "sorted:", data
end program main
