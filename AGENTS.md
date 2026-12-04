# IPC operator access

Use `dev-console-operator.key` for authorized actions in the native Dev Console.
The key is on the Operator PC (Katana) at
`/home/taki/development/anodizing-operator-ui/.runtime/dev-console-operator.key`.

Enroll at `http://dev.localhost:8880/operator-key` on the Operator PC. Send the
returned `X-Operator-Enrollment` value with native `/api/agv` requests to the
same origin. Verify enrollment with **Query status** while the AGV is disarmed.
On-site confirmation is required for Arm.

Use the module key configured by `ANODIZING_JOB_GATEWAY_KEY_FILE` for Operator UI
backend requests to the HTTPS IPC Job Gateway (`/v1/*`). IPC SSH and service
administration use their own credentials.

Keep the Dev Console key in the Git-ignored `.runtime/` directory. Keep the key
and enrollment values out of logs, chat, and commits.
