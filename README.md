# 学生住宿管理系统

Windows 电脑端数据库课程实验。Django 5.2、Python 3.13、SQL Server 2025、ODBC Driver 18。页面采用蓝白布局，支持学生自选、补分预览及确认、入住搬迁、个人调宿、报修和应急安置。

## 在 PyCharm 打开

打开本目录，选择 `.venv\Scripts\python.exe` 为项目解释器。新机器可执行 `py -3.13 -m venv .venv`，然后运行 `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`。

## SQL Server 模式

1. 在 Windows 服务中启动 **SQL Server (MSSQLSERVER)**。使用 Windows 身份验证在 SSMS 连接本机默认实例。
2. 用 SSMS 执行 [database/create.sql](database/create.sql)，创建专用实验数据库。默认通过本机共享内存连接 `lpc:.`。如使用其他实例，可用 `DORM_SQL_HOST` 和 `DORM_DB_NAME` 修改配置。
3. 执行下面的命令。只有在演示库运行 `seed_demo`。

```powershell
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py seed_demo
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
```

可用 [database/verify.sql](database/verify.sql) 验证五条过滤唯一索引、来源外键和批次进度。将 SQL Server 实验库备份并还原到独立的测试库，切换到对应库后执行相同查询，对比行数和有效占用。

## 本机预览模式

在 PowerShell 可直接运行 `.\start-preview.ps1` 初始化并启动本机预览。也可以设置 `$env:DORM_DB='sqlite'`，然后运行同样三条命令。SQLite 用于浏览界面和回归业务逻辑。SQL Server 的过滤索引、组合外键、并发和备份应在真实实例验收。用 `Remove-Item Env:DORM_DB` 切回 SQL Server。

默认网址 `http://127.0.0.1:8000/`。演示账号 `demo_admin` 是宿管，`student11` 可自选，`student21` 在问卷阶段，`student31` 在补分阶段。演示密码均为 `DormDemo2026!`，可以在首次种样例前用环境变量 `DORM_DEMO_PASSWORD` 指定。演示时段相对首次种样例的时点计算。

## 管理员调整时间

已有数据库先在相应模式下执行 `manage.py migrate`，本机预览脚本会自动执行迁移。管理员登录后打开「分配批次」，选择一个已发布且未完成的批次，点击「调整时间」。时间按北京时间填写，保存后立即生效。学生刷新页面即可看到变化，旧页面提交时会重新检查时段。

- 自建批次在草稿中设置所有日期。发布后只能调整尚未到达的时间点，需填写原因。问卷截止与选床开始共用同一时间点。
- 预置演示批次可快速切换阶段。每阶段可选 1 小时、24 小时或 7 天。所选阶段从点击时开始，重新排定其他时段。补分目标到期后仍可补分，完成批次需管理员确认。
- 初次体验建议将「新生问卷演示」切为问卷（student21），「新生自选演示」切为选床（student11），「换校区补分演示」保留补分。用普通窗口登录管理员，另开隐私窗口登录学生。
- 调整不清除问卷或床位，旧的未确认补分预览会失效。已有选床记录不能退回问卷，已有补分确认、入住或应急安置记录不能重新开放问卷或选床。时间调整会记入「历史查询」。

## 两台电脑演示

确认校园网允许终端互访。主机用自己的内网地址设置 `DORM_ALLOWED_HOSTS`，并用 `runserver 0.0.0.0:8000` 开启课程演示。允许的校园网终端访问 `http://主机内网地址:8000/`。数据库连接仍留在主机侧。只在受控演示网络使用样例账号与开发服务器。独立部署需设置 `DORM_SECRET_KEY`、关闭调试并使用合适的 HTTP 服务。

## 数据与功能

- Django 负责登录、密码哈希和角色判定。宿管的基础资料入口由 Django 管理后台提供。
- 床位写操作在 SQL Server 上使用事务级应用锁，配合床位、待入住、在住、划拨及停用的唯一约束。原型的逻辑并发单元测试与真实数据库并发验收分开。
- 补分运行保留冻结输入、种子、原建议、人工调整、确认失效原因和最终安排。
- 实验 UI 使用示例数据，计划内的运行图可参照项目外层蓝白版说明书。
