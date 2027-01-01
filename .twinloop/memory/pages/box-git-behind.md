# The box git that stays behind

- Gotcha (found 2027-01-01): the box's git is kept between sessions, and "your new commits aren't in the box" compares `Box._own_mark` (HEAD and refs, not commits). Before the fix on branch `fix/box-git-stuck` it stayed for good when the agent only changed branch and nothing moved; only `:goal drop` (with a stopped goal) empties the box, no other command does. <!-- src: src/twinloop/box.py, tests/test_box_git.py · seen: 2027-01-01 -->
