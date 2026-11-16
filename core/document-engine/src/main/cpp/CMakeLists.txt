cmake_minimum_required(VERSION 3.18.1)
project("llama_jni")

# Set C++ standard
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

# Add llama.cpp sources
set(LLAMA_SOURCES
    # Core llama.cpp files
    llama.cpp
    ggml.cpp
    # Add other required llama.cpp implementation files as needed
)

# Create shared library for JNI
add_library(llama_jni SHARED
    # JNI wrapper
    llama_jni.cpp
    
    # llama.cpp files
    ${LLAMA_SOURCES}
)

# Find and link required packages
find_package(ZLIB REQUIRED)
find_package(Threads REQUIRED)

# Include directories
target_include_directories(llama_jni PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}
    ${CMAKE_CURRENT_SOURCE_DIR}/../java/com/offlineai/platform/core/document/engine/llm
)

# Link libraries
target_link_libraries(llama_jni
    ${ZLIB_LIBRARIES}
    Threads::Threads
)

# Set compiler options
set_target_properties(llama_jni PROPERTIES
    PREFIX ""
    SUFFIX ".so"
)

# Optimization flags for release builds
if(CMAKE_BUILD_TYPE STREQUAL "Release")
    target_compile_options(llama_jni PRIVATE
        -O3
        -DNDEBUG
        -ffunction-sections
        -fdata-sections
        -Wl,--gc-sections
        # Symbol stripping for release builds
        -s
    )
    
    # Additional release optimization flags
    target_compile_definitions(llama_jni PRIVATE
        RELEASE_BUILD=1
    )
endif()

# Define compiler flags for debug builds
if(CMAKE_BUILD_TYPE STREQUAL "Debug")
    target_compile_options(llama_jni PRIVATE
        -O0
        -g
        -DDEBUG_BUILD=1
    )
endif()

# Define standard compiler flags
target_compile_options(llama_jni PRIVATE
    -Wall
    -Wextra
    -Wno-unused-function
    -Wno-unused-variable
    -Wno-unused-parameter
)