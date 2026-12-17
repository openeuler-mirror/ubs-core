#!/bin/bash

# ***********************************************************************
# Copyright: (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
# script for the buid entry for ubs compents on openeuler.
# ***********************************************************************

set -euo pipefail

# 函数内命令（后台命令）失败时，立即退出函数
set -o errtrace
# 脚本内命令（前台命令）失败时，立即退出脚本
set -o errexit


# 用法: ./wrapper.sh <root_dir> <module_type> [其他参数...]
ROOT_DIR="${1:?缺少 root_dir}"
MODULE_TYPE="${2:?缺少 module_type}"
LOCAL_DEPEND="${3:?缺少 local_depend}"

shift 3   # 拿掉前3个固定参数，剩下的就是"其他参数"

echo "[wrapper] root_dir=$ROOT_DIR"
echo "[wrapper] module_type=$MODULE_TYPE"
echo "[wrapper] local_depend=$LOCAL_DEPEND"
echo "[wrapper] 其余参数个数=$#"

# 需要替换成获取comm的rpm，然后执行安装命令的方式
generate_repos() {
  # 依赖使用最新编译的发布件
  if [ "${LOCAL_DEPEND}" == "true" ]; then
    echo "building uses local depend mode..."
    return 0
  fi
  
  # LOCAL_DEPEND 不是true，则约定传的是地址，直接使用（针对ubs-comm编译异常或变更不兼容的场景）
  if [ -z "${LOCAL_DEPEND:-}" ]; then
    echo "ERROR: LOCAL_DEPEND is empty" >&2
    return 1
  fi

  sudo -n tee /etc/yum.repos.d/local-baes.repo >/dev/null <<EOF
[local_baes1]
name=local_baes1
baseurl=${LOCAL_DEPEND}
gpgcheck=0
enabled=1
EOF

}

sudo dnf install -y dnf-plugins-core rpm-build

case "${MODULE_TYPE}" in 
  ubs-comm)
    if [ "${LOCAL_DEPEND}" == "true" ]; then
      cd "${ROOT_DIR}"

      dnf builddep -y ./ubs-comm.spec
      
      export HCOM_BUILD_RPM=ON
      bash build.sh

      echo "${MODULE_TYPE} rpms output dir: ${ROOT_DIR}/dist/"
      mkdir output
      cp -rf ${ROOT_DIR}/dist/*.rpm output/
      ls "${ROOT_DIR}"/output -l
    else
      echo "skip ubs-comm build, use the artifacts in repos for other depending jobs!"
    fi
    ;;
  ubs-atomic)
    cd "${ROOT_DIR}" 
    bash build.sh package

    echo "${MODULE_TYPE} rpms output dir: ${ROOT_DIR}/dist/release"
    mkdir output
    cp -rf ${ROOT_DIR}/dist/release/*.rpm output/
    ls "${ROOT_DIR}"/output -l
    ;;
  ubturbo)
    cd "${ROOT_DIR}"
    bash build.sh all
    ls "${ROOT_DIR}"/output -l
    ;;
  ubs-mem)
    cd "${ROOT_DIR}"

    generate_repos
    dnf builddep -y --skip-broken ./ubs-mem.spec
    bash build.sh -p

    mkdir output
    echo "${MODULE_TYPE} rpms output dir: ${ROOT_DIR}/build/rpm"
    cp -rf ${ROOT_DIR}/build/rpm/*.rpm output/
    ls "${ROOT_DIR}"/build/rpm -l
    ;;
  ubs-virt)
    sudo dnf install -y clang cjson-devel libbpf libbpf-devel rapidjson-devel bpftool libboundscheck

    cd "${ROOT_DIR}"
    
    mkdir output

    bash virt-awaresched/build.sh package &
    bash ub-device-manager/build_rpm.sh &
    bash ubs-virt-enpu/enpu-manager/deploy/build_rpm.sh &
    bash virt-optimizer/build.sh &

    wait

    cp -rf virt-awaresched/output/*.rpm output/
    cp -rf ub-device-manager/output/*.rpm output/
    cp -rf ubs-virt-enpu/enpu-manager/rpmbuild/RPMS/$(uname -m)/*.rpm output/
    cp -rf virt-optimizer/output/release/*.rpm output/

    echo "${MODULE_TYPE} rpms output dir: ${ROOT_DIR}/output"
    ls "${ROOT_DIR}"/output -l
    ;;
  ubs-engine)
    cd "${ROOT_DIR}"

    generate_repos
    dnf builddep -y --skip-broken ./ubs-engine.spec
    bash build.sh package
    echo "${MODULE_TYPE} rpms output dir: ${ROOT_DIR}/output"
    ls "${ROOT_DIR}"/output -l
    ;;
  ubs-io)
    cd "${ROOT_DIR}"

    generate_repos

    # 安装编译及打包依赖
    dnf install -y --skip-broken liburing-devel openssl-devel rdma-core-devel \
        python3-devel python3-pip python3-pybind11 \
        pybind11-devel python3-setuptools python3-wheel \
        libboundscheck ubs-comm-devel

    # 创建独立的打包目录
    RPM_TOPDIR=$(mktemp -d "$PWD/rpmbuild.XXXXXXXX") || exit 1
    export RPM_TOPDIR

    # Release 编译并打包
    bash ubsio-boostio/build/rpm_pack.sh release

    # 构建产物存储地址归一化
    mkdir output
    echo "${MODULE_TYPE} rpms output dir: ${RPM_TOPDIR}/"
    cp -rf "${RPM_TOPDIR}"/RPMS/$(uname -m)/*.rpm output/
    ls "${ROOT_DIR}"/output -l
    ;;
  ham)
    cd "${ROOT_DIR}"
    bash build.sh -t release --rpm
    echo "${MODULE_TYPE} rpms output dir: ${ROOT_DIR}/output"
    ls "${ROOT_DIR}"/output -l
    ;;
  OmniStateStore)
    EXTRA=()
    ;;
  *)
    echo "::error::未知模块类型: $MODULE_TYPE" >&2
    exit 2
    ;;
esac