import type {EditorJob} from "../shared/site-editor";

export function diagnosticPrompt(language:"ru"|"en",job?:Pick<EditorJob,"id"|"stage"|"step"|"issue">) {
  const status=job && [job.stage,job.step,job.issue].filter(value=>/^[a-zA-Z0-9_]{1,64}$/.test(value)).join(" · ");
  if (language==="ru") return [
    "Подготовь этот компьютер, на котором работает хост Paseo, для локального стенда сайта XCRM.",
    job && "Разбери сбой стенда "+job.id+". Состояние, этап и код ошибки — "+status+". Проверь причину на этом ПК.",
    "Определи ОС. Проверь Git, доступность Docker из среды Paseo, локальный движок Linux-контейнеров в контексте default, Docker Compose, свободное место и права записи.",
    process.platform==="win32" && "Сначала выясни, как настроены Docker Desktop, VMware, VirtualBox и другие среды виртуализации на этом ПК. Учти работающие, приостановленные и выключенные ВМ. Если нужны изменения компонентов Windows, WSL или механизма виртуализации, покажи точный план, влияние на ВМ и способ отката. Запроси моё отдельное согласие в этом чате и дождись ответа. После согласия сам примени согласованные изменения без автоматической перезагрузки.",
    "Установи нужные зависимости из официальных источников с учётом согласований. Перед перезагрузкой ПК или удалением данных запроси отдельное разрешение.",
    "Проверь результат командами git --version, docker --context default info, docker --context default compose version и docker --context default run --rm --network none python:3.11-slim python --version.",
    "Работай только с локальным окружением стенда. Оставь учётные данные, содержимое резервных копий и изменения сайта за пределами диагностики. Сообщи причину сбоя, выполненные изменения и результат проверки. Если требуется действие пользователя, укажи какое.",
  ].filter(Boolean).join("\n\n");
  return [
    "Prepare this computer, which runs the Paseo host, for a local XCRM site preview.",
    job && "Investigate preview "+job.id+". Its status, step and error code are "+status+". Verify the cause on this computer.",
    "Identify the OS. Check Git, Docker discovery from Paseo, the local Linux container engine in the default context, Docker Compose, free disk space and write access.",
    process.platform==="win32" && "First inventory Docker Desktop, VMware, VirtualBox and other virtualization products on this host, including running, suspended and powered-off VMs. If Windows components, WSL or the virtualization backend need changes, show the exact plan, impact on existing VMs and rollback steps. Ask for my separate approval in this chat and wait for my reply. After approval, apply the agreed changes yourself without an automatic reboot.",
    "Install required dependencies from official sources within the agreed scope. Ask separately before rebooting the computer or deleting data.",
    "Verify the result with git --version, docker --context default info, docker --context default compose version and docker --context default run --rm --network none python:3.11-slim python --version.",
    "Work only on the local preview environment. Keep credentials, backup contents and website edits outside this task. Report the cause, changes made and verification results. Identify any action the user needs to take.",
  ].filter(Boolean).join("\n\n");
}
