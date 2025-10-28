import os
import time
import json
import logging
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.chrome.service import Service as ChromeService
from selenium.common.exceptions import (
    TimeoutException,
    NoSuchElementException
)
from webdriver_manager.chrome import ChromeDriverManager

# Ruta al archivo de progreso
PROGRESS_FILE = "progress.json"

def cargar_progreso():
    """Carga el progreso desde el archivo JSON."""
    try:
        if os.path.exists(PROGRESS_FILE):
            with open(PROGRESS_FILE, 'r') as f:
                return json.load(f)
        return {
            "last_execution": "",
            "processed_dates": {},
            "current_date": ""
        }
    except Exception as e:
        logging.error(f"Error al cargar el progreso: {e}")
        return {
            "last_execution": "",
            "processed_dates": {},
            "current_date": ""
        }

def guardar_progreso(progreso):
    """Guarda el progreso en el archivo JSON."""
    try:
        with open(PROGRESS_FILE, 'w') as f:
            json.dump(progreso, f, indent=4)
    except Exception as e:
        logging.error(f"Error al guardar el progreso: {e}")

def fecha_ya_procesada(fecha, progreso):
    """Verifica si una fecha ya fue procesada completamente."""
    return fecha in progreso["processed_dates"]

def marcar_fecha_procesada(fecha, progreso):
    """Marca una fecha como procesada completamente."""
    progreso["processed_dates"][fecha] = {
        "completed": True,
        "timestamp": datetime.now().isoformat()
    }
    guardar_progreso(progreso)


# --- Configuración de logging ---
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("automatizacion.log", encoding='utf-8')
    ]
)

def iniciar_driver():
    """Inicializa y retorna una instancia del navegador Chrome."""
    service = ChromeService(ChromeDriverManager().install())
    driver = webdriver.Chrome(service=service)
    return driver

from datetime import datetime, timedelta
import shutil

def detectar_tipo_archivo(ruta_archivo):
    """Detecta el tipo de archivo basado en su contenido"""
    try:
        # Leer los primeros bytes del archivo
        with open(ruta_archivo, 'rb') as f:
            magic_bytes = f.read(4)
        
        # Detectar PDF - Los archivos PDF comienzan con %PDF
        if magic_bytes.startswith(b'%PDF'):
            return '.pdf'
        
        # Detectar XML - Buscar el inicio típico de un archivo XML
        with open(ruta_archivo, 'r', encoding='utf-8') as f:
            try:
                primeras_lineas = f.read(1000)  # Leer los primeros 1000 caracteres
                if '<?xml' in primeras_lineas or '<xml' in primeras_lineas:
                    return '.xml'
            except UnicodeDecodeError:
                pass  # Si no se puede leer como texto, no es XML
        
        return None
    except Exception as e:
        logging.error(f"Error al detectar tipo de archivo {ruta_archivo}: {e}")
        return None

def sanitize_identifier(identificador):
    """Sanitiza un identificador para usarlo en nombres de archivo: deja solo letras, números, guiones y guiones bajos."""
    if not identificador:
        return None
    # Reemplazar cualquier carácter que no sea alfanumérico por guion bajo
    import re
    ident = re.sub(r'[^A-Za-z0-9\-_.]', '_', identificador)
    # Limitar longitud razonable
    return ident[:64]


def renombrar_archivo_seguro(ruta_vieja, identificador=None):
    """Renombra un archivo a su tipo correcto usando solo el identificador como nombre.
    
    Por ejemplo: 'undefined' -> 'BM0616275.xml'
    En caso de conflicto: 'BM0616275-1.xml'
    """
    try:
        # Detectar el tipo de archivo
        tipo_archivo = detectar_tipo_archivo(ruta_vieja)
        if not tipo_archivo:
            logging.error(f"No se pudo determinar el tipo de archivo para {ruta_vieja}")
            return None

        # Obtener el directorio
        directorio = os.path.dirname(ruta_vieja)
        
        # Usar el identificador como nombre base
        if not identificador:
            logging.error("Se requiere un identificador para renombrar el archivo")
            return None
            
        ident_seguro = sanitize_identifier(identificador)
        nuevo_nombre = f"{ident_seguro}{tipo_archivo}"
        ruta_nueva = os.path.join(directorio, nuevo_nombre)

        # Si existe, agregar número al final
        if os.path.exists(ruta_nueva):
            contador = 1
            while os.path.exists(ruta_nueva):
                nuevo_nombre = f"{ident_seguro}-{contador}{tipo_archivo}"
                ruta_nueva = os.path.join(directorio, nuevo_nombre)
                contador += 1

        # Renombrar el archivo
        os.rename(ruta_vieja, ruta_nueva)
        logging.info(f"Archivo renombrado exitosamente a: {nuevo_nombre}")
        return ruta_nueva

    except Exception as e:
        logging.error(f"Error al renombrar el archivo: {e}")
        return None


def _is_temporary_download(filename):
    """Detecta si un nombre de archivo corresponde a una descarga temporal (Chrome/otros)."""
    n = filename.lower()
    return n.endswith('.crdownload') or n.endswith('.part') or '.crdownload' in n or '.part' in n


def _file_is_stable(path, wait_seconds=1.0, checks=2):
    """Comprueba que el tamaño del archivo no cambie durante `checks` comprobaciones separadas por `wait_seconds`.
    Retorna True si estable (probablemente la descarga finalizó).
    """
    try:
        last_size = os.path.getsize(path)
    except OSError:
        return False

    for _ in range(checks):
        time.sleep(wait_seconds)
        try:
            new_size = os.path.getsize(path)
        except OSError:
            return False
        if new_size != last_size:
            last_size = new_size
            continue
    return True


def _wait_for_downloaded_files(carpeta_descargas, expected=2, since_time=None, timeout=60):
    """Espera hasta `expected` archivos descargados que cumplan condiciones:
    - Nombre contiene 'undefined' (asumido por el sitio)
    - No tiene extensión temporal (.crdownload/.part)
    - Fue modificado/creado después de `since_time` (si se provee)
    - Su tamaño está estable

    Retorna la lista de rutas encontradas (puede tener menos de expected si timeout).
    """
    start = time.time()
    encontrados = []
    vistos = set()

    while (time.time() - start) < timeout and len(encontrados) < expected:
        try:
            candidatos = os.listdir(carpeta_descargas)
        except OSError:
            time.sleep(0.5)
            continue

        for nombre in candidatos:
            if nombre in vistos:
                continue
            # filtrado por nombre
            if 'undefined' not in nombre.lower():
                continue
            # evitar temporales
            if _is_temporary_download(nombre):
                continue
            ruta = os.path.join(carpeta_descargas, nombre)
            try:
                mtime = os.path.getmtime(ruta)
            except OSError:
                continue
            # Si se proporcionó since_time, ignorar archivos antiguos
            if since_time and mtime < (since_time - 5):
                continue

            # Esperar estabilidad de tamaño
            if not _file_is_stable(ruta, wait_seconds=1.0, checks=2):
                continue

            encontrados.append(ruta)
            vistos.add(nombre)
            if len(encontrados) >= expected:
                break

        if len(encontrados) < expected:
            time.sleep(0.5)

    return encontrados

def crear_estructura_carpetas(fecha):
    """Crea la estructura de carpetas numeradas."""
    # Usamos directamente la ruta de la carpeta Enero que ya existe
    carpeta_enero = r"C:\\Users\\dforero\\Pictures\\Convertidor_Archivos\\Comprobantes Recibidos\\2020\\Enero"
    
    # Extraer el día del mes de la fecha (DD/MM/YYYY)
    dia = fecha.split('/')[0]
    
    # Creamos la carpeta numerada dentro de Enero
    ruta_fecha = os.path.join(carpeta_enero, dia)
    
    # Creamos las carpetas PDF, XML y DIAN dentro de la carpeta numerada
    carpetas = ['PDF', 'XML', 'DIAN']
    rutas_creadas = {}
    
    for carpeta in carpetas:
        ruta_completa = os.path.join(ruta_fecha, carpeta)
        os.makedirs(ruta_completa, exist_ok=True)
        rutas_creadas[carpeta] = ruta_completa
    
    return rutas_creadas
    

def procesar_descargas(driver, fecha):
    """Procesa las descargas para una fecha específica."""
    try:
        logging.info(f"Iniciando proceso para fecha: {fecha}")
        
        # Ingresamos la fecha desde
        fecha_desde = WebDriverWait(driver, 10).until(
            EC.presence_of_element_located((By.ID, 'fechaDesde'))
        )
        fecha_desde.clear()
        fecha_desde.send_keys(fecha)
        time.sleep(1)
        actions = webdriver.ActionChains(driver)
        actions.send_keys(Keys.RETURN)
        actions.perform()
        time.sleep(2)

        # Ingresamos la fecha hasta
        fecha_hasta = WebDriverWait(driver, 10).until(
            EC.presence_of_element_located((By.ID, 'fechaHasta'))
        )
        fecha_hasta.clear()
        fecha_hasta.send_keys(fecha)
        time.sleep(1)
        actions = webdriver.ActionChains(driver)
        actions.send_keys(Keys.RETURN)
        actions.perform()
        time.sleep(2)

        # Click en el botón buscar - usando un XPath específico y esperando que sea clickeable
        boton_buscar = WebDriverWait(driver, 10).until(
            EC.element_to_be_clickable((By.XPATH, '//button[@id="buscar" and @class="btn btn-primary" and contains(@onclick, "doSubmit") and contains(text(), "Realizar")]'))
        )
        boton_buscar.click()
        time.sleep(15)  # Aumentamos el tiempo de espera para asegurar que los resultados se carguen  # Esperamos a que se cargue la tabla

        # Encontramos todas las filas de la tabla
        filas = driver.find_elements(By.CSS_SELECTOR, '#table > tbody > tr')
        logging.info(f"Se encontraron {len(filas)} filas en la tabla para la fecha {fecha}")

        # Crear la estructura de carpetas UNA vez para la fecha (se usará dentro del bucle)
        rutas_carpetas = crear_estructura_carpetas(fecha)

        # Iteramos por cada fila
        for i, fila in enumerate(filas):
            try:

                # Extraer el identificador único de la fila (ej. <a onclick="showDetModal(...)">LLC12984</a>)
                identificador = None
                try:
                    enlace = fila.find_element(By.CSS_SELECTOR, 'td a[onclick*="showDetModal"]')
                    identificador = enlace.text.strip()
                    if not identificador:
                        identificador = f"fila{i+1}"
                except Exception:
                    identificador = f"fila{i+1}"
                logging.info(f"Identificador extraído para fila {i+1}: {identificador}")

                # Encontramos el botón de descarga en la fila actual
                boton_descarga = fila.find_element(By.CSS_SELECTOR, 'button.btn.btn-default[onclick*="openInvoiceFileDownloadModal"]')
                boton_descarga.click()
                time.sleep(2)
                
                # Seleccionamos los checkboxes de XML y PDF
                xml_checkbox = WebDriverWait(driver, 10).until(
                    EC.presence_of_element_located((By.ID, 'xml_invoice'))
                )
                pdf_checkbox = driver.find_element(By.ID, 'pdf_representation')
                
                if not xml_checkbox.is_selected():
                    xml_checkbox.click()
                if not pdf_checkbox.is_selected():
                    pdf_checkbox.click()
                time.sleep(1)
                
                # Click en el botón continuar
                boton_continuar = driver.find_element(By.XPATH, '//*[@id="download"]')
                boton_continuar.click()
                time.sleep(1)  # Espera corta para que inicie la descarga

                # Esperamos y hacemos clic en el botón Aceptar del modal de confirmación
                boton_aceptar = WebDriverWait(driver, 10).until(
                    EC.presence_of_element_located((By.CSS_SELECTOR, '#download_confirmation > div > div > div.modal-footer > button'))
                )
                boton_aceptar.click()
                time.sleep(1)  # Esperamos a que se cierre el modal

                # Esperar a que aparezcan los dos archivos undefined en Descargas (máx 60s)
                carpeta_descargas = os.path.join(os.path.expanduser('~'), 'Downloads')
                descarga_inicio = time.time()

                rutas_encontradas = _wait_for_downloaded_files(carpeta_descargas, expected=2, since_time=descarga_inicio, timeout=60)

                archivos_procesados = 0
                if not rutas_encontradas:
                    logging.error("No se encontraron archivos 'undefined' nuevos en el tiempo esperado")
                else:
                    for ruta_archivo in rutas_encontradas:
                        # Pasamos el identificador para que se incorpore al nombre final
                        nueva_ruta = renombrar_archivo_seguro(ruta_archivo, identificador)
                        if nueva_ruta:
                            archivo_nuevo = os.path.basename(nueva_ruta)
                            # Mover el archivo a su carpeta correspondiente
                            if archivo_nuevo.lower().endswith('.pdf'):
                                shutil.move(nueva_ruta, os.path.join(rutas_carpetas['PDF'], archivo_nuevo))
                                logging.info(f"Archivo PDF movido a: {rutas_carpetas['PDF']}")
                                archivos_procesados += 1
                            elif archivo_nuevo.lower().endswith('.xml'):
                                # Mover a la carpeta XML (no copiamos aquí)
                                destino_xml = os.path.join(rutas_carpetas['XML'], archivo_nuevo)
                                shutil.move(nueva_ruta, destino_xml)
                                logging.info(f"Archivo XML movido a: {rutas_carpetas['XML']}")
                                archivos_procesados += 1
                        else:
                            logging.error(f"No se pudo procesar el archivo undefined: {ruta_archivo}")

                if archivos_procesados < 2:
                    logging.error(f"Solo se procesaron {archivos_procesados} archivos de los 2 esperados")

                time.sleep(1)  # Pequeña pausa antes de la siguiente descarga
                
                logging.info(f"Descarga completada para la fila {i + 1}")
                
            except Exception as e:
                logging.error(f"Error procesando la fila {i + 1}: {e}")
                continue
        
        # Una vez que terminamos de procesar todas las filas para la fecha,
        # crear una copia de todos los XML en la carpeta DIAN (copia por fecha)
        try:
            xml_dir = rutas_carpetas.get('XML')
            dian_dir = rutas_carpetas.get('DIAN')
            copiados = 0
            if xml_dir and dian_dir and os.path.exists(xml_dir):
                for nombre_xml in os.listdir(xml_dir):
                    if nombre_xml.lower().endswith('.xml'):
                        src = os.path.join(xml_dir, nombre_xml)
                        dst = os.path.join(dian_dir, nombre_xml)
                        try:
                            shutil.copy2(src, dst)
                            copiados += 1
                        except Exception as e:
                            logging.error(f"Error copiando {src} -> {dst}: {e}")
            logging.info(f"Copia final a DIAN completada para la fecha {fecha}. Archivos copiados: {copiados}")
        except Exception as e:
            logging.error(f"Error durante la copia final a DIAN para la fecha {fecha}: {e}")

        logging.info(f"Proceso de descarga completado para la fecha {fecha}")
        return True
        
    except Exception as e:
        logging.error(f"Error procesando la fecha {fecha}: {e}")
        return False

def login(driver):
    """Realiza el proceso de login en el sitio."""
    try:
        driver.maximize_window()
        logging.info("WebDriver iniciado y maximizado.")
        driver.set_script_timeout(180)
        driver.get('https://cenf.cen.biz/site/')
        time.sleep(2)
        
        user_input = WebDriverWait(driver, 50).until(
            EC.presence_of_element_located((By.XPATH, '//*[@id="username"]'))
        )
        pass_input = driver.find_element(By.XPATH, '//*[@id="password"]')
        user_input.send_keys('javier.perdomo@copservir.co')
        pass_input.send_keys('Temporal1*')
        # Simulamos 4 tabuladores y un Enter
        actions = webdriver.ActionChains(driver)
        for _ in range(2):
            actions.send_keys(Keys.TAB)
        actions.send_keys(Keys.RETURN)
        actions.perform()
        time.sleep(20)
        
        # Click directo en el botón de login
        login_button = driver.find_element(By.XPATH, '//*[@id="button-login"]')
        login_button.click()
        time.sleep(1)  # Aumentamos el tiempo de espera para asegurar que la página cargue
        
        # Click en el primer botón del menú
        first_menu = driver.find_element(By.CSS_SELECTOR, 'body > section > div.leftpanel > div.leftpanelinner > ul > li:nth-child(2) > a')
        first_menu.click()
        time.sleep(1)
        
        # Click en el segundo botón del submenú
        second_menu = driver.find_element(By.CSS_SELECTOR, 'body > section > div.leftpanel > div.leftpanelinner > ul > li.nav-parent.nav-active > ul > li:nth-child(5)')
        second_menu.click()
        time.sleep(1)  # Esperamos a que cargue la página
        
        # Seleccionamos "Comprobantes Recibidos" del dropdown
        from selenium.webdriver.support.ui import Select
        dropdown = Select(driver.find_element(By.ID, 'queryType'))
        dropdown.select_by_value('VOUCHERS_RECEIVED')
        time.sleep(1)


        # Cargar progreso
        progreso = cargar_progreso()
        
        # Configuración de fechas
        fecha_inicial = datetime.strptime('01/01/2020', '%d/%m/%Y')
        fecha_final = datetime.strptime('31/01/2020', '%d/%m/%Y')  # Solo enero 2020
        
        # Retomar desde la última fecha si existe
        if progreso["current_date"]:
            try:
                fecha_actual = datetime.strptime(progreso["current_date"], '%d/%m/%Y')
                logging.info(f"Retomando desde la fecha guardada: {progreso['current_date']}")
            except:
                fecha_actual = fecha_inicial
        else:
            fecha_actual = fecha_inicial
        
        intentos_maximos = 3  # Número máximo de intentos por fecha
        
        while fecha_actual <= fecha_final:
            fecha_str = fecha_actual.strftime('%d/%m/%Y')
            logging.info(f"Procesando fecha: {fecha_str}")
            
            intentos = 0
            exito = False
            
            while intentos < intentos_maximos and not exito:
                try:
                    if procesar_descargas(driver, fecha_str):
                        exito = True
                        fecha_actual += timedelta(days=1)
                        time.sleep(5)  # Pausa entre fechas exitosas
                    else:
                        intentos += 1
                        if intentos < intentos_maximos:
                            logging.warning(f"Reintentando fecha {fecha_str} (intento {intentos + 1})")
                            time.sleep(10)  # Espera más larga entre reintentos
                        else:
                            logging.error(f"No se pudo procesar la fecha {fecha_str} después de {intentos_maximos} intentos")
                            fecha_actual += timedelta(days=1)  # Avanzamos aunque haya fallado
                except Exception as e:
                    logging.error(f"Error procesando fecha {fecha_str}: {e}")
                    intentos += 1
                    if intentos >= intentos_maximos:
                        fecha_actual += timedelta(days=1)  # Avanzamos si excedimos los intentos
                    time.sleep(10)
            
            # Refrescar la página cada 5 días para evitar problemas de sesión
            if fecha_actual.day % 5 == 0:
                driver.refresh()
                time.sleep(5)
                # Volver a seleccionar los dropdowns necesarios
                dropdown = Select(driver.find_element(By.ID, 'queryType'))
                dropdown.select_by_value('VOUCHERS_RECEIVED')
                time.sleep(1)
                dropdown = Select(driver.find_element(By.ID, 'tipoEmisor'))
                dropdown.select_by_value('Externo')
                time.sleep(1)
            
        logging.info("Proceso de descarga completado para todas las fechas")
        
    except (TimeoutException, NoSuchElementException) as e:
        logging.error(f"Error en login o navegación: {e}")
        raise

def main():
    """Función principal del script."""
    try:
        driver = iniciar_driver()
        login(driver)
    except Exception as e:
        logging.error(f"Error en la ejecución: {e}")
        raise
    finally:
        driver.quit()

if __name__ == '__main__':
    main()