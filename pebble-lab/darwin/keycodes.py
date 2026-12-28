"""Physical ANSI key positions shared by the Win32 and scheduled event paths."""

ANSI = dict(zip('abcdefghijklmnopqrstuvwxyz0123456789',
                (0, 11, 8, 2, 14, 3, 5, 4, 34, 38, 40, 37, 46, 45, 31, 35, 12, 15, 1, 17, 32, 9, 13, 7, 16, 6,
                 29, 18, 19, 20, 21, 23, 22, 26, 28, 25), strict=True))
