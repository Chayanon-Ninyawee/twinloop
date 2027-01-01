# The box git that stays behind

- Gotcha (found 2027-01-01): the box's git is kept between sessions, and "your new commits aren't in the box" compares `Box._own_mark` (HEAD and refs, not commits). Before the fix (in `main` since 2027-01-01, `Box._holds_no_commit_of_its_own`) it stayed for good when the agent only changed branch and nothing moved; only `:goal drop` (with a stopped goal) empties the box, no other command does. <!-- src: src/twinloop/box.py, tests/test_box_git.py · seen: 2027-01-01 · checked: 2027-01-02 -->
- Gotcha: `git add .twinloop/memory` sweeps in other pages' uncommitted edits. Add your own pages by name. <!-- src: inferred · seen: 2027-01-01 -->
- Gotcha: the user's unfinished cherry-pick, rebase or stash conflict travels into the box's git, and can't be resolved from the box: give the user the commands. <!-- src: inferred · seen: 2027-01-01 -->
- The user's workflow: the agent works on a new branch, never commits to, merges into or moves `main`; the user pushes, opens a pull request and merges with "Rebase and merge". See [[protected-branches]]. <!-- src: user, CLAUDE.md · seen: 2027-01-01 -->
