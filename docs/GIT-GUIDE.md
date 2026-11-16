# Git 协作教学：两个人同时改一个文件会怎样

写给第一次参与多人项目的人。看完你应该能回答三个问题：

1. 别人先合并了，我的代码会丢吗？
2. 为什么会有冲突？
3. 冲突了到底怎么修？

---

## 一、先建立三个概念

### 提交（commit）是快照

每次 `git commit`，Git 会把当时的全部文件存一份快照，并给它一个编号。

```bash
git log --oneline
a1b2c3d feat: #6 导出增强
9f8e7d6 feat: #1 文本清洗
```

### 分支（branch）只是一张标签

分支不是文件夹，也不是复制一份代码。它只是**指向某个提交的标签**。

```
main    →  a1b2c3d
feat/x  →  7c6d5e4
```

所以「开分支」几乎没有成本，随便开。

### 合并（merge）是三方合并

Git 合并时会找三个东西：

- **base**：两个分支分开时的那个提交（共同祖先）
- **ours**：你分支上的改动
- **theirs**：main 上别人的改动

然后比较：**谁改了哪些行**。

- 改的是不同行 → 两边都保留，自动合并
- 改的是同一行 → Git 不知道听谁的，交给你决定，这就是冲突

---

## 二、场景：A 和 B 同时改 `web/app.js`

初始状态，两人都从同一个提交出发：

```
main:  A---B---C
            \
feat/B:      D---E
```

（A 从 C 开分支，B 也从 C 开分支）

### 第 1 步：A 先做完，合并进 main

A 提 PR → review → 合并。main 变成：

```
main:  A---B---C---F
            \
feat/B:      D---E
```

**关键：B 的分支完全没有变化。** B 的 D、E 两个提交还在，代码一行没少。

### 第 2 步：B 要跟上 main

B 在本地做：

```bash
git checkout main
git pull
git checkout feat/B
git merge main
```

这时候 Git 开始做三方合并。

#### 情况 A：两人改的位置不重叠

A 改的是文件顶部的搜索框，B 改的是底部的字段渲染。Git 自动合并，**没有任何提示**，B 直接继续干活。

#### 情况 B：两人改到了同一段

Git 会在文件里插标记：

```js
<<<<<<< HEAD
// B 的改动：点击原文高亮
detailPane.innerHTML = renderWithHighlight(data);
=======
// main 上 A 的改动：导出按钮
detailPane.innerHTML = renderWithExport(data);
>>>>>>> main
```

这时文件处于「冲突状态」，Git 不让你继续，直到你手工处理。

B 要做的是：

1. 打开文件，读懂两边各自想干什么
2. 合成一个正确的版本，删掉三行标记
3. 跑测试
4. 提交

```bash
git add web/app.js
git commit -m "merge: 合并 main，保留导出与高亮"
git push
```

B 的 PR 会自动刷新，冲突提示消失，可以合并了。

---

## 三、合并之后，B 的 PR 会怎样

| B 的状态 | 会发生什么 |
| --- | --- |
| 还没提交 | 分支不受影响，先 commit 再同步 main |
| 已提交未推送 | 本地 `git merge main` 解决即可 |
| 已推送、PR 还开着 | GitHub 显示「This branch has conflicts」，合不进去；解决后 push 自动恢复 |
| 已推送、PR 已合并 | 正常结束 |

**任何情况下 main 的合并都不会主动删掉 B 的分支。** 唯一会让代码消失的，是 B 在解决冲突时自己删掉了对方的内容。

---

## 四、冲突解决的标准流程

```bash
# 1. 先确认工作区干净（没有未提交的改动）
git status

# 2. 同步 main
git checkout main
git pull
git checkout 你的分支
git merge main

# 3. 打开冲突文件，搜索 <<<<<<<
#    保留需要的内容，删除三条标记线

# 4. 跑测试
.venv\Scripts\python tests/test_core.py

# 5. 提交并推送
git add .
git commit -m "merge: 同步 main 并解决冲突"
git push
```

### 判断保留哪边的方法

不要凭感觉删。问三个问题：

1. 这段代码是谁的功能？删了会不会坏？
2. 两段是不是都要？大多数时候是**两个都留，按正确顺序排列**
3. 改完能不能通过测试？测试是唯一客观标准

拿不准就截图发群里，让写这段的两个人一起看。

---

## 五、绝对不要做的事

| 命令 | 后果 |
| --- | --- |
| `git push -f` | 覆盖远端历史，别人的提交可能丢失 |
| `git checkout -- .` | 丢弃所有未提交改动，你今天的活全没 |
| 用自己整份文件覆盖 main | 对方的功能直接消失，且没人发现 |
| 删掉冲突标记但删掉了对方代码 | 功能静默丢失，测试可能还过 |
| 在未提交时 `git pull` | 改动被搅乱，容易误删 |

---

## 六、为什么不建议新手用 rebase

`git rebase main` 也能同步 main，历史更干净，但它会**改写你的提交编号**。改写后推送必须 `git push -f`，一旦操作失误，别人基于你的分支的工作会乱。

新手阶段统一用 `git merge main`。等你能解释清楚 rebase 每一步在干什么，再用。

---

## 七、日常习惯（能避免 90% 的冲突）

1. **开工前说清楚改哪些文件**，在 Issue 下写一行
2. **同一文件同一时间只留一个人改**，其他人排队
3. **每天同步一次 main**，别攒一周
4. **小步提交**，改一个函数就 commit 一次
5. **PR 早点开 Draft**，让别人知道你在动哪块
6. **合并顺序排好**，前一个合完群里说一声

---

## 八、命令速查

```bash
# 看当前状态（最常用，出问题先看这个）
git status

# 看分支
git branch

# 开分支并切换
git checkout -b feat/issue-1

# 提交
git add .
git commit -m "feat: #1 文本清洗"

# 推送分支
git push -u origin feat/issue-1

# 同步 main 到自己的分支
git checkout main
git pull
git checkout feat/issue-1
git merge main

# 看某次提交改了什么
git show 提交编号

# 看谁改了某一行
git blame 文件名
```

---

## 九、自测

做完下面三道题，说明你真的看懂了：

1. A 和 B 都改了 `app.js`，A 先合并。B 的代码会丢吗？为什么？
2. B 的 PR 页面显示「有冲突」，是 B 的代码写错了吗？
3. 解决冲突时，`<<<<<<<`、`=======`、`>>>>>>>` 这三行应该怎么处理？

参考答案：

1. 不会。B 的分支指向自己的提交，main 的合并不影响它；B 只需把 main 合并进来。
2. 不是。冲突只代表两边改了同一处，Git 需要人来做选择。
3. 都是标记，处理完必须删掉；保留的内容是两边合并后的正确版本，不是简单二选一。

---

遇到文档没覆盖的情况，把 `git status` 的输出和报错截图发群里。
