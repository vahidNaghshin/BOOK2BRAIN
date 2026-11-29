# Retrieval evaluation: library_v1 v1

Model: `bedrock:amazon.titan-embed-text-v2:0@1024` · k = 10 · questions: 17 · dataset status: **draft**, written by AI assistant (Claude Opus 5.5), drafted from the extracted titles; not checked against the books

> **Draft.** The relevance judgements have not been reviewed by a person. Use these numbers to check that
> the harness works and to compare changes, never as a statement of retrieval quality.

| Metric | Value |
|---|---|
| recall@10 (DRAFT dataset: not a quality figure) | 0.63 |
| MRR (DRAFT dataset: not a quality figure) | 0.64 |
| hit@1 (DRAFT dataset: not a quality figure) | 0.53 |

| Question | Recall | First relevant rank | Missing items | Top 3 results |
|---|---|---|---|---|
| ebm-01: How can the energy a model assigns to an answer be converted into a probability? | 0.67 | 1 | partition function | How to turn energies into probabilities; Energy-guided model; Driving a car |
| ebm-02: What stops an energy-based model from giving every input the same low energy during training? | 0.00 | – | contrastive methods; regularized methods; energy collapse | Training an energy-based model; Energy-based models give more flexibility than probabilistic models; energy-based models (EBMs) |
| ebm-03: Which training criterion keeps the variance of each embedding dimension up and decorrelates the dimensions? | 1.00 | 1 | – | variance-invariance-covariance regularization (VICReg); maximize the information content of learned representations about respective input data; Regularization terms |
| ebm-04: How could a system plan complex actions over several time scales? | 1.00 | 1 | – | Planning complex action sequences by decomposing them into sequences of subtasks; Learning to plan complex action sequences; planning |
| ebm-05: How can one model give several different plausible predictions for the same input? | 0.67 | 2 | latent variables | Multiple predictions; Using latent variables to produce multiple predictions; A great challenge of SSL for the future AI systems is (1) to represent uncertainty in the prediction and (2) to allow for multiple predictions being equally probable for a single input, i.e., multimodal predictions. |
| ebm-06: What do you get when you marginalise the latent variable out of the energy instead of minimising over it? | 0.50 | 3 | free energy | Latent variable energy function (marginalization form); Latent variable energy function (minimization form); Inference in latent variable EBMs by minimization or marginalization |
| ebm-07: How does a network learn by reconstructing an input that has been corrupted? | 1.00 | 1 | – | Denoising autoencoder (AE); Denoising problem; reconstruction error |
| ebm-08: Which loss lowers the energy of a correct pair while raising the energy of a wrong one by a margin? | 1.00 | 1 | – | pairwise hinge loss; margin; Contrastive methods using the pairwise hinge loss |
| ebm-09: What are the modules of the proposed autonomous intelligent agent architecture? | 0.60 | 2 | world model; perception module | Such an autonomous AI may have a modular structure.; proposed AI architecture; autonomous intelligence |
| ebm-10: Which older neural networks store memories as minima of an energy function? | 0.00 | – | Hopfield networks; Boltzmann machine | Standard deterministic architecture for prediction or regression; energy function; Latent variable energy function (minimization form) |
| av-01: How are sound and images aligned in a shared embedding space without labels? | 0.67 | 1 | Audio-Visual Correspondence and Temporal Synchronization | Multi-Modal Contrastive Learning; Audio-visual representation learning; Global Embeddings |
| av-02: How is a raw audio waveform turned into a time-frequency picture a network can read? | 0.00 | – | Short-Time Fourier Transform / STFT; spectrogram; log-Mel spectrogram | Audio signal representations; Short-Time Fourier Transform (STFT) and log-Mel spectrogram; Sampling analog audio signals into waveforms |
| av-03: How can audio and video be represented as sequences of discrete codes for a language-model-style generator? | 0.67 | 1 | unified multimodal tokenization | Discrete Token Representations; Vector quantization models discretize audio into token sequences, enabling language-model-style sequence modeling and generation.; Audio-Visual data representation |
| av-04: Which kinds of generative model produce sound from video or video from sound? | 0.25 | 3 | Audio-Visual Cross-Modal Generation; Diffusion models; Conditional Audio-Visual Generation | video-to-audio generation, such as generating soundtracks, speech, or spatial audio from visual inputs; Audio-visual generation; Generative Adversarial Networks (GANs) |
| av-05: How can an embodied agent use what it hears to find its way through a house? | 1.00 | 5 | – | embodied QA and manipulation; Embodied QA and manipulation involve agents reasoning and acting based on audio-visual inputs.; Audio-visual navigation uses sensory cues to guide movement. |
| lib-01: How does a generator learn by trying to fool a discriminator? | 1.00 | 1 | – | Generative Adversarial Networks (GANs); generative adversarial networks (GANs); continuous-time generators |
| lib-02: How can a model learn useful features from unlabelled data by predicting parts of it? | 0.67 | 1 | Self-Supervised Representation Learning | self-supervised learning (SSL); Learning representations and predictive models of the world; Structured prediction |
