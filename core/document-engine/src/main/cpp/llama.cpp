// Mock llama.cpp implementation for build purposes
// In a real implementation, this would be the actual llama.cpp source files

#include "llama.h"
#include <vector>
#include <string>

// Mock implementation - actual llama.cpp would contain all the real functionality
extern "C" {

// Mock llama context structure
struct llama_context {
    // Mock context members
    int context_size;
    bool valid;
};

// Mock llama model structure  
struct llama_model {
    // Mock model members
    std::string model_path;
    int vocab_size;
};

// Mock context creation
llama_context* llama_new_context_with_model(llama_model* model, const char* params) {
    llama_context* ctx = new llama_context();
    ctx->context_size = 2048; // Default context size
    ctx->valid = true;
    return ctx;
}

// Mock context destruction
void llama_free_context(llama_context* ctx) {
    if (ctx) {
        delete ctx;
    }
}

// Mock model loading
llama_model* llama_load_model_from_file(const char* path, const char* params) {
    llama_model* model = new llama_model();
    model->model_path = std::string(path);
    model->vocab_size = 32000; // Default vocab size
    return model;
}

// Mock model destruction
void llama_free_model(llama_model* model) {
    if (model) {
        delete model;
    }
}

// Mock context validation
bool llama_context_is_valid(llama_context* ctx) {
    return ctx && ctx->valid;
}

// Mock logits access
int llama_get_logits(llama_context* ctx, float* logits) {
    // Mock implementation
    return 0;
}

// Mock token decoding
bool llama_decode(llama_context* ctx, const int32_t* tokens, int32_t n_tokens) {
    // Mock implementation
    return true;
}

// Mock token to string conversion  
int llama_get_token_str(llama_context* ctx, int32_t token, char* buf, int32_t buf_size) {
    // Mock implementation
    return 0;
}

// Mock vocab size
int llama_get_vocab_size(const llama_model* model) {
    return model ? model->vocab_size : 0;
}

} // extern "C"