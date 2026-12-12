# One image, one process per role: the container's argument picks the role.
FROM python:3.13-slim
RUN useradd --create-home swarm && mkdir /data && chown swarm /data
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY ground ground
COPY physics physics
COPY flight flight
COPY swarm swarm
ENV SPACERACE_VAR=/data PYTHONUNBUFFERED=1 SWARM_CONSOLE_HOST=0.0.0.0
USER swarm
ENTRYPOINT ["python", "-m"]
CMD ["swarm", "console"]
