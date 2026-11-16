# 协作注意事项

新人先看 [docs/ONBOARDING.md](docs/ONBOARDING.md)。想搞懂「为什么会有冲突、别人的合并会不会影响我」，看 [docs/GIT-GUIDE.md](docs/GIT-GUIDE.md)。

## 开工前

- 在 Issue 下回一句「领 #编号」，把自己设为 Assignee
- 再写一行：**准备改哪些文件**
- 超出这个范围，先在群里说一声

## 分支与 PR

```bash
git checkout main
git pull
git checkout -b feat/issue-1-简述
```

- 一个 Issue 一个分支，做完就提 PR
- **不许直接推 main**
- PR 标题带编号：`feat: #1 PDF 文本清洗`
- PR 描述写三行：改了哪些文件、怎么验证的、截图

## 同一文件不许两个人同时改

容易撞车的是这几个：

```
web/app.js  web/styles.css  web/index.html
app/api.py  app/store.py  app/parsers.py
```

- 改之前先说，别人在改就排队
- 每天同步一次 main，别攒一周
- 小步提交，别一个 commit 改十个文件

冲突了这样处理：

```bash
git merge main
```

打开文件，保留两边需要的内容，删掉 `<<<<<<<`、`=======`、`>>>>>>>` 标记，然后：

```bash
git add .
git commit
git push
```

- 不许 `git push -f`
- 不许 `git checkout -- .`
- 不许直接删对方的代码

## 合并门槛

三样缺一不可：

1. `git pull` 后 `tests/test_core.py` 全过
2. 有一个同学 review 过
3. PR 描述里有截图或测试输出

**测试没过不许合，PR 说不清不许合。**

## 每天

- 22:00 前群里一句话：做了什么 / 卡在哪
- 卡住超过 2 小时就喊，别自己耗
- 周五晚上 demo，没合并的 PR 不算完成

## 红线

- 不提交 `.env`、`data/`、`.venv`
- 不提交任何 Key、token
- 不为了过测试去改测试
- 不代别人提交代码

## 卡住了

- 报错截图发群里，别只说「不行」
- 不会写就把 Issue 链接丢给 agent：按范围和验收做，先给计划，再改代码，跑测试，最后截图
