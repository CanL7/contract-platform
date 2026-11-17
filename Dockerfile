# 基础运行镜像
FROM python:3.13-slim

# 设置容器内工作目录
WORKDIR /app

# 先复制依赖文件，利用镜像缓存加速构建
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 复制全部项目代码
COPY . .

# 暴露服务端口
EXPOSE 8100

# 容器启动命令
CMD ["python", "-m", "app.main"]
