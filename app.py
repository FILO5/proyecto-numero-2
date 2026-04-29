# =============================================================
# SISTEMA INTELIGENTE DE OPTIMIZACIÓN DE INVENTARIO
# Archivo principal del servidor web (backend)
# =============================================================
# Novedades en esta versión:
#   - Campo "stock_actual" por producto (para alertas de stock crítico)
#   - Endpoint /api/reporte_pdf que genera y descarga un PDF
#     con el estado completo del inventario usando ReportLab
# =============================================================

from flask import Flask, render_template, request, jsonify, send_file
import os
import io                          # para generar el PDF en memoria (sin guardar en disco)
from datetime import datetime      # para la fecha del reporte
from pymongo import MongoClient
from pymongo import errors as pymongo_errors

# --- ReportLab: librería para generar PDFs desde Python ---
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import cm
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable
)
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT


# =============================================================
# CONFIGURACIÓN
# =============================================================

aplicacion = Flask(__name__)

MONGO_URI = os.environ.get("MONGO_URI", "mongodb://localhost:27017/")
MONGO_DB  = os.environ.get("MONGO_DB",  "inventario")

cliente_mongo       = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
db                  = cliente_mongo[MONGO_DB]
coleccion_productos = db["productos"]


# --- DATOS DE EJEMPLO ---
def inicializar_datos_ejemplo():
    """
    Inserta productos de ejemplo si la colección está vacía.
    Se incluye el campo stock_actual que representa las unidades
    físicas actualmente en el almacén.
    """
    if coleccion_productos.count_documents({}) == 0:
        productos_ejemplo = [
            {
                "nombre":           "Producto A",
                "historial_ventas": [45, 52, 48, 55, 50, 47, 53, 51, 49, 54],
                "tiempo_entrega":   2,
                "stock_seguridad":  20,
                "stock_actual":     180   # unidades en almacén ahora mismo
            },
            {
                "nombre":           "Producto B",
                "historial_ventas": [20, 25, 18, 22, 24, 19, 21, 23, 20, 26],
                "tiempo_entrega":   1,
                "stock_seguridad":  10,
                "stock_actual":     25    # ⚠ cerca del ROP (31.8)
            },
            {
                "nombre":           "Producto C",
                "historial_ventas": [100, 95, 110, 105, 98, 102, 107, 103, 99, 108],
                "tiempo_entrega":   3,
                "stock_seguridad":  50,
                "stock_actual":     300   # OK
            },
        ]
        coleccion_productos.insert_many(productos_ejemplo)
        print("✓ Datos de ejemplo insertados en MongoDB.")

inicializar_datos_ejemplo()


# =============================================================
# ALGORITMO DE OPTIMIZACIÓN
# =============================================================

def promedio_movil(historial_ventas, n=5):
    """
    Calcula el promedio móvil de las últimas N ventas.
    Retorna 0.0 si no hay historial.
    """
    if not historial_ventas:
        return 0.0
    ventana = historial_ventas[-n:] if len(historial_ventas) >= n else historial_ventas
    return round(sum(ventana) / len(ventana), 2)


def punto_reposicion(demanda_promedio, tiempo_entrega, stock_seguridad):
    """
    ROP = Demanda Promedio x Tiempo de Entrega + Stock de Seguridad
    """
    return round(demanda_promedio * tiempo_entrega + stock_seguridad, 2)


def analizar_producto(documento):
    """
    Genera el análisis completo de un producto desde un documento MongoDB.

    Incluye el campo "alerta_stock" que el frontend usa para
    mostrar alertas visuales cuando el stock está en niveles críticos:
        - "critico":  stock_actual <= ROP           → fila roja, pedir YA
        - "advertencia": stock_actual <= ROP * 1.2  → fila amarilla, pedir pronto
        - "ok":       stock está en niveles seguros → sin alerta
    """
    nombre    = documento["nombre"]
    historial = documento.get("historial_ventas", [])
    tiempo    = documento.get("tiempo_entrega", 1)
    stock_seg = documento.get("stock_seguridad", 0)
    # stock_actual es None si no fue ingresado (producto sin inventario registrado)
    stock_actual = documento.get("stock_actual", None)

    promedio = promedio_movil(historial)
    rop      = punto_reposicion(promedio, tiempo, stock_seg)

    # --- Determinar nivel de alerta ---
    # Si no hay stock_actual registrado, no podemos calcular alerta
    if stock_actual is None:
        alerta = "sin_dato"
    elif stock_actual <= rop:
        alerta = "critico"          # 🔴 pedir inmediatamente
    elif stock_actual <= rop * 1.2:
        alerta = "advertencia"      # 🟡 pedir pronto (dentro del 20% del ROP)
    else:
        alerta = "ok"               # 🟢 stock suficiente

    return {
        "nombre":            nombre,
        "demanda_promedio":  promedio,
        "tiempo_entrega":    tiempo,
        "stock_seguridad":   stock_seg,
        "stock_actual":      stock_actual,
        "punto_reposicion":  rop,
        "historial_ventas":  historial,
        "alerta":            alerta,   # ← NUEVO: usado por el frontend para colorear filas
    }


# =============================================================
# GENERADOR DE PDF (ReportLab)
# =============================================================

# Colores de la marca para el PDF
COLOR_ACENTO  = colors.HexColor("#ff2d78")   # rosa/magenta de la app
COLOR_OSCURO  = colors.HexColor("#0a0a0f")   # fondo oscuro
COLOR_GRIS    = colors.HexColor("#f4f4f8")   # fondo de filas alternas
COLOR_ROJO    = colors.HexColor("#ff3b30")   # alerta crítica
COLOR_AMARILLO= colors.HexColor("#ffcc00")   # alerta advertencia
COLOR_VERDE   = colors.HexColor("#34c759")   # stock OK


def generar_pdf_reporte(productos_analizados):
    """
    Genera un reporte PDF completo del inventario usando ReportLab.

    El PDF se crea completamente en memoria (sin tocar el disco)
    usando un objeto io.BytesIO. Flask lo sirve directamente
    como descarga al navegador.

    Parámetros:
        productos_analizados (list): lista de dicts devueltos por analizar_producto()

    Retorna:
        io.BytesIO: buffer con el contenido del PDF listo para enviar
    """
    # Buffer en memoria: evitamos escribir archivos temporales en disco
    buffer = io.BytesIO()

    # Configuración del documento
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=2*cm,
        leftMargin=2*cm,
        topMargin=2.5*cm,
        bottomMargin=2*cm,
        title="Reporte de Inventario — INVEN.AI",
        author="Sistema Inteligente de Inventario"
    )

    # Estilos de texto base
    estilos = getSampleStyleSheet()

    # --- Estilos personalizados ---
    estilo_titulo = ParagraphStyle(
        "Titulo",
        parent=estilos["Title"],
        fontSize=24,
        textColor=COLOR_ACENTO,
        spaceAfter=4,
        fontName="Helvetica-Bold",
        alignment=TA_LEFT,
    )
    estilo_subtitulo = ParagraphStyle(
        "Subtitulo",
        parent=estilos["Normal"],
        fontSize=10,
        textColor=colors.HexColor("#7878a0"),
        spaceAfter=2,
        fontName="Helvetica",
        alignment=TA_LEFT,
    )
    estilo_seccion = ParagraphStyle(
        "Seccion",
        parent=estilos["Heading2"],
        fontSize=11,
        textColor=colors.HexColor("#1a1a26"),
        spaceBefore=16,
        spaceAfter=8,
        fontName="Helvetica-Bold",
    )
    estilo_formula = ParagraphStyle(
        "Formula",
        parent=estilos["Normal"],
        fontSize=9,
        textColor=colors.HexColor("#444466"),
        backColor=colors.HexColor("#f0f0f8"),
        borderPad=8,
        spaceAfter=16,
        fontName="Courier",
        leftIndent=12,
        rightIndent=12,
        leading=16,
    )
    estilo_pie = ParagraphStyle(
        "Pie",
        parent=estilos["Normal"],
        fontSize=8,
        textColor=colors.HexColor("#aaaacc"),
        alignment=TA_CENTER,
        fontName="Helvetica",
    )

    # --- Fecha y hora del reporte ---
    ahora = datetime.now().strftime("%d/%m/%Y a las %H:%M")

    # ==========================================================
    # CONSTRUCCIÓN DEL CONTENIDO (story)
    # ReportLab usa el patrón "Platypus": se construye una lista
    # de elementos (story) y el doc los distribuye en páginas.
    # ==========================================================
    contenido = []

    # ── ENCABEZADO ─────────────────────────────────────────────
    contenido.append(Paragraph("INVEN.AI", estilo_titulo))
    contenido.append(Paragraph("Sistema Inteligente de Optimización de Inventario", estilo_subtitulo))
    contenido.append(Paragraph(f"Reporte generado el {ahora}", estilo_subtitulo))
    contenido.append(Spacer(1, 0.3*cm))
    contenido.append(HRFlowable(width="100%", thickness=2, color=COLOR_ACENTO))
    contenido.append(Spacer(1, 0.4*cm))

    # ── RESUMEN EJECUTIVO ───────────────────────────────────────
    contenido.append(Paragraph("Resumen del Inventario", estilo_seccion))

    # Contamos productos por nivel de alerta
    total      = len(productos_analizados)
    criticos   = sum(1 for p in productos_analizados if p["alerta"] == "critico")
    advertencia= sum(1 for p in productos_analizados if p["alerta"] == "advertencia")
    ok         = sum(1 for p in productos_analizados if p["alerta"] == "ok")
    sin_dato   = sum(1 for p in productos_analizados if p["alerta"] == "sin_dato")

    # Tabla de resumen en 4 columnas
    datos_resumen = [
        # Fila de encabezados
        ["Total Productos", "Stock Crítico 🔴", "Advertencia 🟡", "Stock OK 🟢"],
        # Fila de valores
        [str(total), str(criticos), str(advertencia), str(ok)],
    ]
    tabla_resumen = Table(datos_resumen, colWidths=[4.2*cm, 4.2*cm, 4.2*cm, 4.2*cm])
    tabla_resumen.setStyle(TableStyle([
        # Encabezados
        ("BACKGROUND",   (0,0), (-1,0), COLOR_OSCURO),
        ("TEXTCOLOR",    (0,0), (-1,0), colors.white),
        ("FONTNAME",     (0,0), (-1,0), "Helvetica-Bold"),
        ("FONTSIZE",     (0,0), (-1,0), 9),
        ("ALIGN",        (0,0), (-1,-1), "CENTER"),
        ("VALIGN",       (0,0), (-1,-1), "MIDDLE"),
        ("TOPPADDING",   (0,0), (-1,-1), 8),
        ("BOTTOMPADDING",(0,0), (-1,-1), 8),
        # Valores
        ("BACKGROUND",   (0,1), (-1,1), COLOR_GRIS),
        ("FONTNAME",     (0,1), (-1,1), "Helvetica-Bold"),
        ("FONTSIZE",     (0,1), (-1,1), 18),
        ("TEXTCOLOR",    (0,1), (0,1), colors.HexColor("#1a1a26")),   # total
        ("TEXTCOLOR",    (1,1), (1,1), COLOR_ROJO),                   # críticos
        ("TEXTCOLOR",    (2,1), (2,1), colors.HexColor("#cc8800")),    # advertencia
        ("TEXTCOLOR",    (3,1), (3,1), COLOR_VERDE),                  # ok
        # Bordes
        ("GRID",         (0,0), (-1,-1), 0.5, colors.HexColor("#ddddee")),
        ("ROUNDEDCORNERS", [4]),
    ]))
    contenido.append(tabla_resumen)
    contenido.append(Spacer(1, 0.5*cm))

    # ── FÓRMULA DEL ALGORITMO ──────────────────────────────────
    contenido.append(Paragraph("Algoritmo Utilizado", estilo_seccion))
    contenido.append(Paragraph(
        "ROP = Demanda Promedio (últimas 5 semanas)  ×  Tiempo de Entrega  +  Inventario de Seguridad\n"
        "Alerta CRÍTICA si: Stock Actual ≤ ROP\n"
        "Alerta ADVERTENCIA si: Stock Actual ≤ ROP × 1.2",
        estilo_formula
    ))

    # ── TABLA DETALLADA DE PRODUCTOS ───────────────────────────
    contenido.append(Paragraph("Detalle por Producto", estilo_seccion))

    # Encabezados de la tabla principal
    encabezados = [
        "Producto",
        "Stock\nActual",
        "Dem.\nPromedio",
        "T. Entrega\n(sem)",
        "Inv.\nSeguridad",
        "ROP\nCalculado",
        "Estado",
    ]

    filas_tabla = [encabezados]

    # Una fila por producto
    for p in productos_analizados:
        # Texto y color del estado
        if p["alerta"] == "critico":
            estado_texto = "CRÍTICO"
        elif p["alerta"] == "advertencia":
            estado_texto = "ADVERTENCIA"
        elif p["alerta"] == "ok":
            estado_texto = "OK"
        else:
            estado_texto = "SIN DATO"

        stock_texto = str(p["stock_actual"]) if p["stock_actual"] is not None else "—"

        filas_tabla.append([
            p["nombre"],
            stock_texto,
            str(p["demanda_promedio"]),
            str(p["tiempo_entrega"]),
            str(p["stock_seguridad"]),
            str(p["punto_reposicion"]),
            estado_texto,
        ])

    # Anchos de columna proporcionales al contenido
    anchos_col = [4.5*cm, 2.2*cm, 2.2*cm, 2.2*cm, 2.2*cm, 2.2*cm, 2.5*cm]
    tabla_productos = Table(filas_tabla, colWidths=anchos_col, repeatRows=1)

    # Estilo base de la tabla
    estilo_tabla = [
        # Encabezado
        ("BACKGROUND",    (0,0), (-1,0), COLOR_OSCURO),
        ("TEXTCOLOR",     (0,0), (-1,0), colors.white),
        ("FONTNAME",      (0,0), (-1,0), "Helvetica-Bold"),
        ("FONTSIZE",      (0,0), (-1,0), 8),
        ("ALIGN",         (0,0), (-1,-1), "CENTER"),
        ("VALIGN",        (0,0), (-1,-1), "MIDDLE"),
        ("TOPPADDING",    (0,0), (-1,-1), 7),
        ("BOTTOMPADDING", (0,0), (-1,-1), 7),
        # Filas alternas
        ("ROWBACKGROUNDS",(0,1), (-1,-1), [colors.white, COLOR_GRIS]),
        # Nombre del producto alineado a la izquierda
        ("ALIGN",         (0,1), (0,-1), "LEFT"),
        ("FONTNAME",      (0,1), (0,-1), "Helvetica-Bold"),
        ("FONTSIZE",      (0,1), (-1,-1), 8),
        # Bordes
        ("GRID",          (0,0), (-1,-1), 0.4, colors.HexColor("#ddddee")),
        ("LINEBELOW",     (0,0), (-1,0), 1.5, COLOR_ACENTO),
    ]

    # Aplicamos colores de alerta fila por fila
    for i, p in enumerate(productos_analizados, start=1):
        fila = i  # la fila 0 es el encabezado
        if p["alerta"] == "critico":
            # Fondo rojo suave en toda la fila
            estilo_tabla.append(("BACKGROUND", (0,fila), (-1,fila), colors.HexColor("#fff0f0")))
            # Color rojo en la columna ROP y Estado
            estilo_tabla.append(("TEXTCOLOR",  (5,fila), (6,fila), COLOR_ROJO))
            estilo_tabla.append(("FONTNAME",   (6,fila), (6,fila), "Helvetica-Bold"))
            # Borde izquierdo rojo
            estilo_tabla.append(("LINEAFTER",  (0,fila), (0,fila), 3, COLOR_ROJO))
        elif p["alerta"] == "advertencia":
            estilo_tabla.append(("BACKGROUND", (0,fila), (-1,fila), colors.HexColor("#fffbee")))
            estilo_tabla.append(("TEXTCOLOR",  (5,fila), (6,fila), colors.HexColor("#cc8800")))
            estilo_tabla.append(("FONTNAME",   (6,fila), (6,fila), "Helvetica-Bold"))
            estilo_tabla.append(("LINEAFTER",  (0,fila), (0,fila), 3, COLOR_AMARILLO))
        elif p["alerta"] == "ok":
            estilo_tabla.append(("TEXTCOLOR",  (6,fila), (6,fila), COLOR_VERDE))

    tabla_productos.setStyle(TableStyle(estilo_tabla))
    contenido.append(tabla_productos)
    contenido.append(Spacer(1, 0.5*cm))

    # ── LEYENDA ────────────────────────────────────────────────
    contenido.append(HRFlowable(width="100%", thickness=0.5, color=colors.HexColor("#ddddee")))
    contenido.append(Spacer(1, 0.2*cm))
    contenido.append(Paragraph(
        "🔴 CRÍTICO: Stock actual ≤ ROP — Realizar pedido inmediatamente      "
        "🟡 ADVERTENCIA: Stock actual ≤ ROP × 1.2 — Planificar pedido pronto      "
        "🟢 OK: Stock suficiente",
        ParagraphStyle("Leyenda", parent=estilos["Normal"],
                       fontSize=7.5, textColor=colors.HexColor("#7878a0"),
                       alignment=TA_CENTER, fontName="Helvetica")
    ))
    contenido.append(Spacer(1, 0.6*cm))

    # ── PIE DE PÁGINA ──────────────────────────────────────────
    contenido.append(HRFlowable(width="100%", thickness=1, color=COLOR_ACENTO))
    contenido.append(Spacer(1, 0.2*cm))
    contenido.append(Paragraph(
        f"INVEN.AI — Sistema Inteligente de Optimización de Inventario · {ahora}",
        estilo_pie
    ))

    # Construimos el PDF: ReportLab pagina automáticamente el contenido
    doc.build(contenido)

    # Regresamos el puntero al inicio del buffer para que Flask pueda leerlo
    buffer.seek(0)
    return buffer


# =============================================================
# RUTAS DEL SERVIDOR
# =============================================================

@aplicacion.route("/")
def inicio():
    """Ruta principal: sirve la página de inicio con todos los productos."""
    documentos = coleccion_productos.find({})
    resultados = [analizar_producto(doc) for doc in documentos]
    return render_template("index.html", productos=resultados)


@aplicacion.route("/api/productos")
def api_obtener_productos():
    """
    API GET: devuelve todos los productos en JSON.
    Ahora incluye el campo "alerta" y "stock_actual" por producto.
    """
    documentos = coleccion_productos.find({})
    resultados = [analizar_producto(doc) for doc in documentos]
    return jsonify(resultados)


@aplicacion.route("/api/agregar_producto", methods=["POST"])
def api_agregar_producto():
    """
    API POST: agrega un nuevo producto.
    Ahora acepta también el campo stock_actual en el cuerpo JSON.

    Cuerpo JSON esperado:
        {
            "nombre": "Arroz 1kg",
            "historial_ventas": [30, 35, 28, 32, 31],
            "tiempo_entrega": 2,
            "stock_seguridad": 15,
            "stock_actual": 80
        }
    """
    cuerpo = request.get_json()
    nombre = cuerpo.get("nombre", "").strip()

    if not nombre:
        return jsonify({"error": "El nombre del producto es obligatorio"}), 400

    if coleccion_productos.find_one({"nombre": nombre}):
        return jsonify({"error": f"Ya existe un producto llamado '{nombre}'"}), 409

    # stock_actual es opcional; si no se envía, queda como None
    stock_actual_raw = cuerpo.get("stock_actual", None)
    stock_actual = float(stock_actual_raw) if stock_actual_raw is not None else None

    nuevo_documento = {
        "nombre":           nombre,
        "historial_ventas": cuerpo.get("historial_ventas", []),
        "tiempo_entrega":   int(cuerpo.get("tiempo_entrega", 1)),
        "stock_seguridad":  float(cuerpo.get("stock_seguridad", 0)),
        "stock_actual":     stock_actual,
    }

    coleccion_productos.insert_one(nuevo_documento)
    return jsonify(analizar_producto(nuevo_documento))


@aplicacion.route("/api/registrar_venta", methods=["POST"])
def api_registrar_venta():
    """
    API POST: registra una venta y descuenta del stock_actual.

    Además de agregar al historial, resta la cantidad vendida del
    stock_actual para mantener el inventario físico actualizado.
    Usa $push para agregar al array y $inc para decrementar stock_actual.

    Cuerpo JSON esperado:
        { "nombre": "Arroz 1kg", "cantidad": 38 }
    """
    cuerpo   = request.get_json()
    nombre   = cuerpo.get("nombre")
    cantidad = cuerpo.get("cantidad")

    documento = coleccion_productos.find_one({"nombre": nombre})
    if not documento:
        return jsonify({"error": "Producto no encontrado"}), 404

    # Construimos la operación de actualización
    operacion = {
        "$push": {"historial_ventas": float(cantidad)}
    }

    # Solo descontamos del stock_actual si existe el campo en el documento
    # $inc con valor negativo = restar
    if documento.get("stock_actual") is not None:
        operacion["$inc"] = {"stock_actual": -float(cantidad)}

    coleccion_productos.update_one({"nombre": nombre}, operacion)

    documento_actualizado = coleccion_productos.find_one({"nombre": nombre})
    return jsonify(analizar_producto(documento_actualizado))


@aplicacion.route("/api/actualizar_stock", methods=["POST"])
def api_actualizar_stock():
    """
    API POST: actualiza manualmente el stock_actual de un producto.
    Útil para reflejar un conteo físico del almacén.

    Cuerpo JSON esperado:
        { "nombre": "Arroz 1kg", "stock_actual": 150 }
    """
    cuerpo       = request.get_json()
    nombre       = cuerpo.get("nombre")
    stock_actual = cuerpo.get("stock_actual")

    if not coleccion_productos.find_one({"nombre": nombre}):
        return jsonify({"error": "Producto no encontrado"}), 404

    coleccion_productos.update_one(
        {"nombre": nombre},
        {"$set": {"stock_actual": float(stock_actual)}}
    )

    documento_actualizado = coleccion_productos.find_one({"nombre": nombre})
    return jsonify(analizar_producto(documento_actualizado))


@aplicacion.route("/api/eliminar_producto", methods=["POST"])
def api_eliminar_producto():
    """API POST: elimina un producto de MongoDB."""
    cuerpo = request.get_json()
    nombre = cuerpo.get("nombre")

    if not coleccion_productos.find_one({"nombre": nombre}):
        return jsonify({"error": "Producto no encontrado"}), 404

    coleccion_productos.delete_one({"nombre": nombre})
    return jsonify({"ok": True, "mensaje": f"'{nombre}' eliminado correctamente"})


@aplicacion.route("/api/reporte_pdf")
def api_reporte_pdf():
    """
    API GET: genera y descarga el reporte PDF del inventario.

    Obtiene todos los productos, genera el PDF en memoria con ReportLab
    y lo envía al navegador como descarga (attachment).

    No recibe parámetros. El nombre del archivo incluye la fecha actual.
    """
    # Obtenemos y analizamos todos los productos
    documentos          = coleccion_productos.find({})
    productos_analizados = [analizar_producto(doc) for doc in documentos]

    # Generamos el PDF en memoria
    buffer_pdf = generar_pdf_reporte(productos_analizados)

    # Nombre del archivo con fecha para fácil identificación
    nombre_archivo = f"inventario_{datetime.now().strftime('%Y%m%d_%H%M')}.pdf"

    # send_file envía el buffer como descarga al navegador
    # as_attachment=True → muestra el diálogo "Guardar como"
    return send_file(
        buffer_pdf,
        mimetype="application/pdf",
        as_attachment=True,
        download_name=nombre_archivo
    )


@aplicacion.route("/api/salud")
def api_salud():
    """Verifica el estado de la app y la conexión a MongoDB."""
    try:
        cliente_mongo.admin.command("ping")
        return jsonify({"estado": "ok", "mongodb": "conectado", "base_de_datos": MONGO_DB})
    except pymongo_errors.ConnectionFailure:
        return jsonify({"estado": "error", "mongodb": "sin conexión"}), 503


# =============================================================
# PUNTO DE ENTRADA
# =============================================================
if __name__ == "__main__":
    aplicacion.run(debug=True, host="0.0.0.0", port=5000)
