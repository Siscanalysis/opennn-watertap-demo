# The ODE version of the reverse osmosis toy: ro_ode/ro_ode.exe.
#
#   ro_ode\build.bat        (Windows: finds Visual Studio and runs the two lines below)
#   cmake -S ro_ode -B ro_ode/build -G Ninja -DCMAKE_BUILD_TYPE=Release -DOPENNN_SOURCE_DIR=<OpenNN tree>
#   cmake --build ro_ode/build
#
# It needs an OpenNN source tree with ODE models: OpenNN dev at badebab8b or later, whose
# opennn/response_optimization/model.h declares ODEModel. The public OpenNN 26.0.3 that the
# other two trainers download does not have them yet.

cmake_minimum_required(VERSION 3.24)
project(opennn_watertap_ro_ode LANGUAGES CXX)

set(OPENNN_SOURCE_DIR "" CACHE PATH "An OpenNN source tree with ODE models (dev badebab8b or later)")

set(model_header "${OPENNN_SOURCE_DIR}/opennn/response_optimization/model.h")
if(EXISTS "${model_header}")
    file(STRINGS "${model_header}" ode_model REGEX "class ODEModel")
endif()
if(NOT ode_model)
    message(FATAL_ERROR "Set OPENNN_SOURCE_DIR to an OpenNN source tree with ODE models "
                        "(OpenNN dev at badebab8b or later); '${OPENNN_SOURCE_DIR}' has none.")
endif()

# The library only: no tests, examples, benchmarks, CUDA, install rules or oneDNN (which only
# speeds up recurrent layers).
set(OpenNN_BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(OpenNN_BUILD_EXAMPLES OFF CACHE BOOL "" FORCE)
set(OpenNN_BUILD_BENCHMARKS OFF CACHE BOOL "" FORCE)
set(OpenNN_DISABLE_CUDA ON CACHE BOOL "" FORCE)
set(OpenNN_INSTALL OFF CACHE BOOL "" FORCE)
set(OpenNN_ENABLE_ONEDNN OFF CACHE STRING "" FORCE)
set(OpenNN_FETCH_ONEDNN OFF CACHE BOOL "" FORCE)

add_subdirectory("${OPENNN_SOURCE_DIR}" opennn)

add_executable(ro_ode main.cpp)
target_link_libraries(ro_ode PRIVATE opennn)

# Next to its source, where run_all.bat looks for it, whatever the configuration.
set_target_properties(ro_ode PROPERTIES RUNTIME_OUTPUT_DIRECTORY "$<1:${CMAKE_CURRENT_SOURCE_DIR}>")
