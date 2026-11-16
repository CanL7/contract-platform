# 新手入门：从接受邀请到第一个 PR

照着做，半小时能走完。卡住就在群里问，别自己耗。

## 0. 接受邀请

打开你邮箱里的 GitHub 邀请邮件，点 **Accept invitation**。
没有邮件的话，直接打开 https://github.com/CanL7/contract-platform ，页面上会有接受按钮。

## 1. 装 Git

```cmd
git --version
```

有版本号就跳过。没有就去 https://git-scm.com/download/win 下载安装，一路下一步。

装完设置名字和邮箱（和 GitHub 账号一致）：

```cmd
git config --global user.name "你的名字"
git config --global user.email "你的邮箱"
```

## 2. 把项目拉下来

先试这个：

```cmd
cd %USERPROFILE%\Desktop
git clone https://github.com/CanL7/contract-platform.git
```

**如果卡住不动、几分钟没反应**，说明 HTTPS 连不上，改用 SSH：

```cmd
ssh-keygen -t ed25519 -C "你的邮箱"
```

一路回车（提示覆盖就输 y）。然后复制公钥：

```cmd
type %USERPROFILE%\.ssh\id_ed25519.pub
```

把输出的整行粘贴到 https://github.com/settings/keys → **New SSH key**。

再建一个文件 `%USERPROFILE%\.ssh\config`，内容：

```
Host github.com
  Hostname ssh.github.com
  Port 443
```

然后重新拉：

```cmd
git clone git@github.com:CanL7/contract-platform.git
ssh -T git@github.com
```

看到 `Hi 你的用户名!` 就成了。

## 3. 跑起来

```cmd
cd contract-platform

py -3.14 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python tests/test_core.py
```

最后看到 `ALL PASS` 才算成功。

> 注意：不要直接敲 `python`，你电脑上的 `python` 可能是个假程序，什么都不输出。统一用 `.venv\Scripts\python`。

启动平台：

```cmd
.venv\Scripts\python -m app.main
```

浏览器打开 http://localhost:8100 ，传一份 `samples/purchase_sample.pdf` 试试。

## 4. 领一个 Issue

打开 https://github.com/CanL7/contract-platform/issues
挑一个，在下面回一句「领 #编号」。然后点 Issue 右侧 **Assignees** 把自己加上。

不会做就看 Issue 里的「背景 / 范围 / 验收」，范围就是边界，验收就是完成标准。

## 5. 开工：分支 → 改 → 提交

```cmd
git checkout -b feat/issue-1-parser
```

改完代码：

```cmd
git add .
git commit -m "feat: #1 PDF 文本清洗"
git push -u origin feat/issue-1-parser
```

**永远不要直接往 main 推**。main 只接受 PR 合并。

## 6. 提 PR

push 之后终端会打印一个链接，点开就是新建 PR 的页面。
或者进仓库 → Pull requests → New pull request，左边选你的分支。

PR 标题写：`feat: #1 PDF 文本清洗`
描述里写三行：

- 改了哪些文件
- 怎么验证的（贴测试输出或截图）
- 有什么没做完的

## 7. 提交前自查

- [ ] `.venv\Scripts\python tests/test_core.py` 全过
- [ ] 没提交 `.env`、`data/`、`.venv`
- [ ] 没有把 Key、token 写进代码
- [ ] PR 描述里有截图或测试输出

## 8. 常见问题

**push 提示 403 / Permission denied**
账号没权限或 SSH 没配好。先跑 `ssh -T git@github.com`，看到 `Hi 用户名!` 才对。

**git 提示 LF will be replaced by CRLF**
Windows 换行提示，不影响，忽略。

**测试挂了**
先看报错文件名，别改测试来凑绿。修不了就在群里发报错截图。

**不知道怎么写**
把 Issue 链接丢给 agent，说：「按这个 Issue 的范围和验收实现，先给计划，再改代码，跑 tests/test_core.py，最后截图。」

## 9. 每天

- 22:00 前群里一句话：今天做了啥 / 卡在哪
- 卡超过 2 小时直接喊
- 周五晚上 demo，没合并的 PR 不算完成
