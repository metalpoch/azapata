# Azapata 🤠

Reservas de asientos de baño en el viejo oeste. FastAPI + Jinja2, sin build frontend.

## Arranque

PostgreSQL es obligatorio; no hay fallback a SQLite. Crea una base `azapata` en tu servidor PostgreSQL y configura su URI:

```bash
cp .env.example .env
# Edita DATABASE_URL en .env con tu URI PostgreSQL.
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Abre http://localhost:8000. La aplicación carga `.env` automáticamente, sin sobrescribir variables del entorno. Al iniciar crea tablas e índices y siembra los tres asientos de forma idempotente; el usuario de PostgreSQL debe tener permiso de creación en el schema.

## MVP didáctico

- Calendario: 3 asientos, franjas de 30 minutos, 09:00–19:00 **UTC**, próximos 60 días.
- Apartar bloquea el asiento durante **3 minutos** para todos. Se libera al expirar o cancelar; confirmar lo convierte en reserva definitiva.
- Máximo 3 apartados activos por navegador; confirmar, liberar o expirar devuelve el cupo.
- **Sin pagos, cobros ni datos bancarios.** Confirmar es una simulación didáctica.
- SSE actualiza disponibilidad cada 2 segundos; transacciones y bloqueos de PostgreSQL protegen los apartados y evitan dobles reservas.
- El sheriff virtual responde con IA mediante OpenRouter y ayuda a navegar. No crea, confirma ni cancela reservas por su cuenta.
- Paisaje western, polvo y parallax con Three.js desde CDN; fallback si no está disponible.

`DATABASE_URL` acepta `postgresql://` o `postgres://`. Codifica caracteres especiales de la contraseña para una URL. No guardes credenciales reales en `.env.example` ni subas `.env`. Los datos anteriores de SQLite no se migran automáticamente.

## Chat con OpenRouter

Configura en `.env`:

```dotenv
OPENROUTER_API_KEY=tu_clave_de_openrouter
OPENROUTER_MODEL=openai/gpt-6-luna
```

El modelo inicial es **GPT-6 Luna**. Puedes cambiar `OPENROUTER_MODEL` por el ID de otro modelo compatible con respuestas JSON estructuradas en OpenRouter. La API key se usa únicamente en el backend; no se envía al navegador. Nunca subas `.env` ni incluyas credenciales reales en `.env.example`.

`OPENROUTER_SYSTEM_PROMPT` permite personalizar las instrucciones. `.env.example` incluye un prompt listo: sheriff en español, limitado a Azapata, que redirige temas ajenos y termina cada párrafo con **YIIIHAAAA!**. Si la variable falta o queda vacía, el backend usa su prompt predeterminado con el mismo ámbito y estilo. Las reglas fijas de dominio y autoridad se añaden siempre; cambiar el prompt no concede acceso a la base de datos ni permisos para modificar reservas. El backend también garantiza el cierre de cada párrafo sin depender de que el modelo siga la instrucción.

Después de editar `.env`, reinicia Uvicorn. Con Compose, recrea la app con `docker compose up -d --force-recreate app`. Las variables definidas en el entorno prevalecen sobre `.env`.

Los mensajes y hasta 8 mensajes previos se envían a OpenRouter; las solicitudes pueden consumir créditos de tu cuenta. El historial se conserva solo en memoria del navegador, sin almacenamiento persistente. No compartas información sensible. Sin API key, el chat devuelve un error de configuración (503), pero el resto de la app sigue funcionando. El asistente solo puede proponer navegación al calendario, disponibilidad o mis reservas; los apartados requieren una acción explícita del usuario.

## Docker

```bash
cp .env.example .env
# Cambia POSTGRES_PASSWORD para la base local de Compose.
docker compose up --build
```

Compose inicia PostgreSQL 17 con almacenamiento persistente y la app como usuario sin privilegios. La app de Compose utiliza el hostname `db`; para un PostgreSQL externo puedes ejecutar la app localmente con tu `DATABASE_URL`. `docker compose down` detiene servicios sin borrar el volumen. Esta demo no incluye autenticación de cuentas: el navegador identifica al dueño mediante una cookie; no es un sistema de producción.

## Validación

Las pruebas de integración requieren `TEST_DATABASE_URL` y crean/eliminan un schema aleatorio por test, sin tocar tablas del schema público. Usa preferiblemente una base dedicada `azapata_test` con permisos para crear schemas:

```bash
TEST_DATABASE_URL=postgresql://azapata:TU_CLAVE@localhost:5432/azapata_test python -m pytest -q
```

Sin esa variable, las pruebas de integración se omiten explícitamente. Cubren concurrencia, expiración, propiedad, confirmación, cupos y horarios. Para exposición pública faltan autenticación, sesiones firmadas y rate limiting contra abuso.

Suite verificada contra PostgreSQL 17: **64 pruebas pasando**, con cobertura del 83% del código de la app. Las 38 pruebas del chat usan respuestas simuladas de OpenRouter: verifican la integración, errores y seguridad sin consumir créditos. La llamada real al modelo requiere tu API key y no se hizo durante estas pruebas. También se comprobó el arranque idempotente y el flujo completo de apartar, confirmar y liberar usando la conexión real.

Antes de exponer el chat públicamente, añade límites de frecuencia, concurrencia y presupuesto en OpenRouter para evitar consumo abusivo de créditos. El Compose de demo publica la app únicamente en localhost.
