# Imagen base ligera
FROM python:3.11-slim

# Variables de entorno (mejor rendimiento y limpieza)
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# Directorio de trabajo
WORKDIR /app

# Instalar dependencias del sistema (opcional pero recomendado)
RUN apt-get update && apt-get install -y \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

# Copiar requirements primero (cache)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Instalar gunicorn
RUN pip install gunicorn

# Copiar el resto del proyecto
COPY . .

# Puerto
EXPOSE 5000

# Comando de producción
CMD ["gunicorn", "-w", "4", "-b", "0.0.0.0:5000", "app:aplicacion"]
