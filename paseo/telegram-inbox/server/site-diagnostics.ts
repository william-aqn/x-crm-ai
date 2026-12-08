import type {EditorJob} from "../shared/site-editor";

export function diagnosticPrompt(language:"ru"|"en",job?:Pick<EditorJob,"id"|"stage"|"step"|"issue">) {
  const status=job && [job.stage,job.step,job.issue].filter(value=>/^[a-zA-Z0-9_]{1,64}$/.test(value)).join(" · ");
  if (language==="ru") return [
    "Подготовь этот компьютер, на котором работает хост Paseo, для локального стенда сайта XCRM.",
    job && "Разбери сбой стенда "+job.id+". Состояние, этап и код ошибки — "+status+". Проверь причину на этом ПК.",
    "Определи ОС. Проверь Git, Docker CLI, локальный движок Linux-контейнеров в контексте default, Docker Compose, свободное место и права записи. На Windows проверь доступность Docker из среды Paseo и используемый Docker Desktop механизм виртуализации.",
    "Сам установи недостающие компоненты из официальных источников, настрой и запусти их. Согласуй с пользователем перезагрузку ПК или удаление данных, если это потребуется.",
    "Проверь результат командами git --version, docker --context default info, docker --context default compose version и docker --context default run --rm --network none python:3.11-slim python --version.",
    "Работай только с локальным окружением стенда. Оставь учётные данные, содержимое резервных копий и изменения сайта за пределами диагностики. Сообщи причину сбоя, выполненные изменения и результат проверки. Если требуется действие пользователя, укажи какое.",
  ].filter(Boolean).join("\n\n");
  return [
    "Prepare this computer, which runs the Paseo host, for a local XCRM site preview.",
    job && "Investigate preview "+job.id+". Its status, step and error code are "+status+". Verify the cause on this computer.",
    "Identify the OS. Check Git, the Docker CLI, a local Linux container engine in the default context, Docker Compose, free disk space and write access. On Windows check Docker discovery from Paseo and the virtualization backend used by Docker Desktop.",
    "Install missing components from official sources, configure them and start them. Ask the user before rebooting the computer or deleting data if either is required.",
    "Verify the result with git --version, docker --context default info, docker --context default compose version and docker --context default run --rm --network none python:3.11-slim python --version.",
    "Work only on the local preview environment. Keep credentials, backup contents and website edits outside this task. Report the cause, changes made and verification results. Identify any action the user needs to take.",
  ].filter(Boolean).join("\n\n");
}
