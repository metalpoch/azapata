# Azapata — Equipo de agentes

Plataforma para **reservar asientos de baños públicos mediante un calendario**.
Stack: **FastAPI + Jinja2** (sin build de frontend: las plantillas las sirve el servidor).

> **Regla de oro del dominio:** un asiento **registrado (seleccionado) pero NO pagado**
> queda **bloqueado temporalmente** (hold con expiración) para los demás usuarios.
> Se libera al expirar o se consolida al completar el pago. Toda decisión debe proteger esto.

## El equipo (los nombres empiezan con la letra de su rol)

| Agente | Rol | Modelo (OpenRouter) | Modo |
|---|---|---|---|
| **Oscar** | 🧠 Orquestador | Claude Sonnet 5.5 | primary (por defecto) |
| **Federico** | 🎨 Frontend — Jinja2, HTML/CSS, JS, mobile-first | Gemini 3.5 Flash | subagent |
| **Barbie** | ⚙️ Backend — FastAPI, reservas, bloqueo temporal, pagos | Claude Sonnet 5.5 | subagent |
| **Teresa** | 🧪 Tester/QA — pytest, concurrencia y expiración | DeepSeek V4 Flash | subagent |
| **Debora** | 🗄️ Base de datos — esquema, migraciones, índices | DeepSeek V4 Pro | subagent |
| **Daniela** | 🚀 DevOps — Docker, CI, secretos, deploy | Qwen 3.6 Flash | subagent |
| **Sergio** | 🔐 Seguridad — revisión (solo lectura) | Claude Sonnet 5.5 | subagent |

## Cómo trabajar

- **Oscar** arranca la sesión (config `default_agent`). Planifica, descompone, delega al
  subagente correcto y revisa la integración.
- **Delegación por rol**: cada tarea va al agente de su rol (frontend no toca backend,
  QA no edita código, Sergio solo revisa y reporta).
- Las definiciones de los agentes viven en `.opencode/agents/*.md` (modelo, permisos y
  prompt por agente). La credencial de OpenRouter se configura con
  `OPENROUTER_API_KEY` o `/connect` → OpenRouter.
- Config del proyecto: `.opencode/opencode.jsonc` (provider + modelos fijos).

## Flujo sugerido para una feature

1. **Oscar** acuerda el plan con el usuario.
2. **Debora** define el esquema → **Barbie** implementa la lógica → **Federico** arma la UI.
3. **Teresa** cubre los escenarios críticos (mismo asiento, expiración, pago sí/no).
4. **Sergio** revisa pagos y concurrencia.
5. **Oscar** integra, verifica y cierra.
