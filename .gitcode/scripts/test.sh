#! /bin/bash

env_install () {
    cd env_install        
    pip install -e . -i https://mirrors.huaweicloud.com/repository/pypi/simple --trusted-host mirrors.huaweicloud.com
    cp ../.gitcode/scripts/env_install/ubs-engine_deploy_params.yaml templates/beiming-ubse-1-1-share-ub/deploy_params.yaml
    cp ../.gitcode/scripts/env_install/ubs-mem_deploy_params.yaml templates/beiming-ubsmem-2nodes/deploy_params.yaml
    cp ../.gitcode/scripts/env_install/ubs-comm_deploy_params.yaml templates/beiming-hcom-1-1-share-ub/deploy_params.yaml
    cp ../.gitcode/scripts/env_install/ubs-virt_deploy_params.yaml templates/beiming-virtualization-1-1-share/deploy_params.example.yaml
    cp ../.gitcode/scripts/env_install/ubs-virt_container-deploy_params.yaml templates/beiming-container-1-3-dpu-ub/deploy_params.yaml
    cp ../.gitcode/scripts/env_install/ubturbo_smap_deploy_params.yaml templates/beiming-rmrs-1-1-container-overcommit/deploy_params.yaml
    cp ../.gitcode/scripts/env_install/fragment_smap_deploy_params.yaml templates/beiming-rmrs-1-1-memory-fragment/deploy_params.yaml
    export PATH=$PATH:/home/jenkins/.local/bin
    export ENV_DEPLOY_SECRET_KEY=zhanlu_simulation_c34f7c
}

test_json () {
    git clone https://gitcode.com/openeuler/ubs-test.git -b master --depth 1
    cd ubs-test
    python3 -m venv .venv && source .venv/bin/activate
    pip install -r requirements.txt --trusted-host mirrors.huaweicloud.com -i https://mirrors.huaweicloud.com/repository/pypi/simple
    pip install -e . --no-deps --trusted-host mirrors.huaweicloud.com -i https://mirrors.huaweicloud.com/repository/pypi/simple
    pytest --version && python3 -c "from libs import TestCase; print('环境验证成功')"
    wget https://gitcode.com/openlibing/openlibing-pytest-executor/releases/download/pytest-testcase-collector-1.0.0/pytest_testcase_collector-1.0.0-py3-none-any.whl
    pip install pytest_testcase_collector-1.0.0-py3-none-any.whl
}

env_id () {
    export PATH=$PATH:/home/jenkins/.local/bin
    export ENV_DEPLOY_SECRET_KEY=zhanlu_simulation_c34f7c
    env_id=$(grep -oP '"env_id"\s*:\s*"\K[^"]+' "./env_install/env-info.json" 2>/dev/null || true)
    echo $env_id
    env-deploy release --pool openlibing \
      --pool-config /tmp/env_deploy_pool_$env_id.yaml \
      --env $env_id
}