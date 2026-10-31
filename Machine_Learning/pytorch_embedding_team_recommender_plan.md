# PyTorch Embedding-Based Pokémon Team Recommender

## 1. Project goal

Build a PyTorch model that recommends complete Pokémon VGC teams or
completes teams around Pokémon selected by a user.

The recommender will use a **learned embedding for each Pokémon** and a
**permutation-invariant team encoder** to represent the Pokémon already
selected. It will score eligible Pokémon as potential additions, select
one, update the team representation, and repeat until the team contains
six Pokémon.

The existing XGBoost ranker will remain a separate component. Once the
generator can produce complete teams, the ranker will evaluate and order
those candidates. Later, its scores can also be used as a reward signal
to fine-tune the PyTorch generator with a policy-gradient method such as
REINFORCE.

### Supported user experiences

-   **Generate from scratch:** Start with an empty team and generate six
    Pokémon.
-   **Complete a partial team:** Start with one to five user-selected
    Pokémon and generate the remaining slots.
-   **Evaluate a complete team:** Pass a six-Pokémon team directly to
    the existing ranker.

The initial version will generate Pokémon species only. Items,
abilities, moves, and Tera types can be added after species generation
works reliably.

------------------------------------------------------------------------

## 2. Overall system architecture

``` text
User input
  ├── Regulation
  └── Zero to five selected Pokémon
          |
          v
PyTorch embedding-based team generator
  1. Embed selected Pokémon
  2. Encode the selected team as a set
  3. Score eligible Pokémon as possible additions
  4. Select one Pokémon
  5. Repeat until the team has six Pokémon
          |
          v
Team validation
  ├── Exactly six Pokémon
  ├── No duplicate species
  └── Regulation and format legality
          |
          v
Feature conversion
  └── Convert the team to the existing XGBoost feature schema
          |
          v
Existing XGBRanker
          |
          v
Ranked recommendations (for example, the top five teams)
```

Keep the generator, validator, feature encoder, ranker, and reward
calculation separate. This makes it possible to change the PyTorch
architecture without rewriting the ranking pipeline.

------------------------------------------------------------------------

## 3. Proposed neural network architecture

### 3.1 Pokémon embeddings

Assign each Pokémon species an integer ID. Use `torch.nn.Embedding` to
map each ID to a trainable vector.

For example, an embedding dimension of 32 means that each Pokémon is
represented by a vector of 32 learned values. The values are not
manually assigned meanings; training adjusts them to help the model
predict Pokémon that belong together.

The embedding dimension should be treated as a hyperparameter. Start
with a modest size, such as 16 or 32, and compare alternatives rather
than assuming a larger embedding is better.

### 3.2 Permutation-invariant team encoder

A Pokémon team is a set, not a sequence. The model should therefore
represent the same team identically regardless of the order in which its
Pokémon are listed.

For the first implementation:

1.  Look up the embedding for each selected Pokémon.
2.  Combine the selected embeddings using mean pooling.
3.  Pass the pooled vector through a small multilayer perceptron (MLP).

Mean pooling is a simple permutation-invariant operation: changing the
order of the Pokémon does not change the resulting team vector.

For an empty team, use a learned start/empty-team representation or a
dedicated start embedding. Include the regulation as a separate
embedding or feature so that recommendations can depend on the format.

### 3.3 Candidate-scoring network

For every Pokémon eligible in the current regulation:

1.  Retrieve its Pokémon embedding.
2.  Combine it with the current team representation and regulation
    representation.
3.  Pass the combined information through an MLP.
4.  Produce one score for that candidate.

Apply a masked softmax across eligible candidates to obtain a
probability distribution.

The mask should exclude: - Pokémon that are already on the team. -
Pokémon that are not legal in the selected regulation. - Any other
candidates disallowed by the project's format rules.

The model can then select one candidate, add it to the team, recompute
the team representation, and repeat until six Pokémon have been
selected.

**Important:** This is an iterative set-conditioned recommender, not a
GRU. It explicitly re-encodes the complete selected set at every
selection step, without depending on a fixed selection order.

------------------------------------------------------------------------

## 4. Supervised training: masked team completion

Start with supervised learning before introducing reinforcement
learning.

Use historical tournament teams as training examples. For each
six-Pokémon team:

1.  Randomly choose a subset of its Pokémon to hide.
2.  Use the remaining Pokémon as the model's input.
3.  Choose one of the hidden Pokémon as the target.
4.  Train the model to assign a high probability to that target among
    the eligible candidates.

Create examples with different numbers of selected Pokémon. This teaches
the model to make recommendations when the user has selected anywhere
from zero to five Pokémon.

Example:

``` text
Original team:
[A, B, C, D, E, F]

Possible training example:
Input:  [A, B, C]
Target: D
Hidden: [E, F]
```

Another example from the same historical team might be:

``` text
Input:  [A, B, C, D, E]
Target: F
```

Randomly choose the target among the hidden Pokémon. Do not teach the
model that one arbitrary position in the source data is always the next
Pokémon.

### Training objective

For the first version, use a candidate-level cross-entropy objective:

``` python
loss = torch.nn.functional.cross_entropy(
    candidate_logits,
    target_indices
)
```

The actual implementation must apply the legality/selection mask before
calculating the softmax or loss. The target must always be an allowed
candidate.

### Prevent data leakage

Split the data chronologically by tournament **before** generating
masked training examples.

-   Earlier tournaments: training set.
-   Later tournaments: validation/test set.

Do not create masked variations first and then randomly split those
rows. That could put variations of the same historical team in both
training and test data.

Use the same chronological evaluation approach as the existing modeling
work wherever practical.

------------------------------------------------------------------------

## 5. Generating teams

At inference time, the model repeatedly selects a Pokémon:

``` text
selected_team = user's selected Pokémon

while len(selected_team) < 6:
    team_vector = encode_as_set(selected_team)
    candidate_scores = score_eligible_pokemon(team_vector)
    probabilities = masked_softmax(candidate_scores)
    next_pokemon = select_candidate(probabilities)
    selected_team.append(next_pokemon)
```

There are two useful selection modes:

-   **Sampling:** Sample from the probability distribution. This creates
    variety and is useful for reinforcement learning.
-   **Greedy selection:** Select the highest-probability candidate. This
    is deterministic but can produce repetitive recommendations.

For the recommender, generate multiple candidates using sampling,
validate them, remove duplicates, and pass the remaining teams to
XGBRanker.

Consider a beam-search or top-k strategy later if simple sampling does
not produce enough diverse, high-quality teams.

------------------------------------------------------------------------

## 6. Integrating the existing XGBRanker

The ranker is a separate evaluator, not part of the PyTorch
computational graph.

For each generated team:

1.  Complete or retrieve its Pokémon configurations as needed by the
    ranker's feature schema.
2.  Convert the team into exactly the same feature representation used
    when training XGBRanker.
3.  Call the ranker's prediction method.
4.  Sort candidate teams by the resulting ranking score.
5.  Return the top recommendations.

The first generator milestone should focus on species selection. If the
ranker requires items, abilities, Tera types, and moves, initially
retrieve or sample valid configurations from historical data. Add neural
predictions for those attributes only after species generation is
working.

### Important ranker limitation

An XGBRanker score is a ranking score, not necessarily a calibrated
probability of winning or making top cut. Its meaning may depend on the
ranking groups used during training.

Treat the score as a relative evaluation signal. Do not describe a score
such as `0.87` as an 87% chance of success unless the model has
separately been calibrated for that interpretation.

------------------------------------------------------------------------

## 7. Later stage: use XGBRanker as a reward

Once supervised team generation works, experiment with reward-based
fine-tuning.

The generator samples a team and records the log probability of each
selection. XGBRanker evaluates the completed team and supplies a reward.
A policy-gradient algorithm such as REINFORCE uses that reward to
increase the probability of decisions associated with better outcomes.

Conceptually:

``` text
PyTorch samples a team
        |
        v
Team validation and feature conversion
        |
        v
XGBRanker evaluates the team
        |
        v
Convert ranker score into a relative reward
        |
        v
REINFORCE updates the generator
```

The ranker does **not** need to be differentiable for REINFORCE. The
reward is used in a gradient estimator based on the log probabilities of
the sampled actions.

A simplified policy-gradient loss is:

``` python
policy_loss = -(
    advantages.detach() * team_log_probs
).mean()
```

Here, `team_log_probs` is the sum of the log probabilities of the
Pokémon selections made for each team. `advantages` measures whether a
team's reward was better or worse than a baseline.

### Reward-training safeguards

Reward optimization can cause the generator to exploit weaknesses in the
ranker rather than produce genuinely strong teams. Reduce this risk by:

-   Keeping supervised learning in the training objective while
    fine-tuning.
-   Using a baseline or normalized/relative rewards within comparable
    candidate pools.
-   Penalizing invalid teams and considering a diversity objective.
-   Keeping the ranker frozen during this experiment.
-   Evaluating recommendations on tournaments not used to train either
    model.
-   Comparing reward-tuned generation against the supervised-only
    generator.

Do not begin REINFORCE until the supervised generator and the complete
generation-to-ranking pipeline have reliable baselines.

------------------------------------------------------------------------

## 8. Evaluation

Evaluate the generator separately from the complete recommendation
system.

### Generator metrics

-   **Validity rate:** Percentage of generated teams that pass
    validation.
-   **Completion accuracy / Hit@k:** Whether held-out team members
    appear among the model's top-k candidate predictions.
-   **Recall@k:** Fraction of hidden team members recovered among the
    top-k predictions.
-   **Diversity:** How different generated teams are from one another.
-   **Conditional completion performance:** Performance when given one,
    two, three, four, or five selected Pokémon.
-   **Duplicate rate:** How often generation produces duplicate teams.

For generation from scratch, also inspect the distribution of generated
Pokémon and team compositions. A high completion score alone does not
establish that generated teams are competitively strong.

### Full-system metrics

Use the existing ranking evaluation metrics where appropriate, including
NDCG@5 or NDCG@8. Compare the final recommendations against meaningful
baselines, such as:

-   Random legal teams.
-   Retrieved historical teams.
-   Supervised-only neural generation.
-   Neural generation followed by XGBRanker.
-   Reward-fine-tuned generation followed by XGBRanker.

Use chronological holdout tournaments for final evaluation.

------------------------------------------------------------------------

## 9. Implementation roadmap

### Phase 1 --- Data preparation

-   [ ] Define a stable Pokémon-to-integer-ID mapping.
-   [ ] Define regulation eligibility masks.
-   [ ] Create chronological train, validation, and test splits by
    tournament.
-   [ ] Generate masked team-completion examples after splitting.
-   [ ] Confirm that each example has a valid target and candidate set.

### Phase 2 --- First PyTorch model

-   [ ] Implement `nn.Embedding` for Pokémon species.
-   [ ] Implement permutation-invariant mean pooling.
-   [ ] Add a regulation representation.
-   [ ] Implement the candidate-scoring MLP.
-   [ ] Apply masks and softmax to eligible candidates.
-   [ ] Train with cross-entropy loss.
-   [ ] Track training and validation loss and completion metrics.

### Phase 3 --- Team generation

-   [ ] Support an empty starting team.
-   [ ] Support one to five user-selected Pokémon.
-   [ ] Iteratively select Pokémon until six are present.
-   [ ] Enforce regulation legality and no duplicate species.
-   [ ] Generate multiple candidates with sampling.
-   [ ] Measure validity, diversity, and completion performance.

### Phase 4 --- XGBRanker integration

-   [ ] Convert generated teams into the existing ranker feature schema.
-   [ ] Supply valid item, ability, move, and Tera configurations if
    required.
-   [ ] Rank generated teams with the existing XGBRanker.
-   [ ] Return the top recommendations.
-   [ ] Compare against retrieval and other baseline generators.

### Phase 5 --- Reward-based fine-tuning

-   [ ] Record the log probability of every sampled selection.
-   [ ] Design a relative reward from XGBRanker scores.
-   [ ] Implement REINFORCE with a reward baseline.
-   [ ] Combine policy-gradient training with a supervised objective.
-   [ ] Monitor diversity and signs of reward exploitation.
-   [ ] Compare reward-tuned results with the supervised-only baseline.

### Phase 6 --- Extend the recommender

Only after species generation is reliable:

-   [ ] Add embeddings for items, abilities, moves, and Tera types.
-   [ ] Predict valid configurations for each selected Pokémon.
-   [ ] Experiment with attention-based set encoders.
-   [ ] Explore more advanced candidate-generation or search methods.

------------------------------------------------------------------------

## 10. Suggested code organization

A possible organization is:

``` text
team_recommender/
├── data/
│   ├── prepare_data.py
│   ├── create_training_examples.py
│   └── pokemon_mapping.py
├── models/
│   ├── embeddings.py
│   ├── team_encoder.py
│   └── candidate_scorer.py
├── training/
│   ├── train_supervised.py
│   ├── evaluate.py
│   └── train_reinforce.py
├── generation/
│   ├── generate_teams.py
│   └── validate_teams.py
├── ranking/
│   ├── feature_encoder.py
│   ├── rank_teams.py
│   └── reward.py
└── notebooks/
    └── experiments.ipynb
```

This is a suggested structure, not a requirement. Notebooks are useful
for exploration, inspecting tensors, visualizing results, and testing
ideas. Put reusable model, data, generation, and training logic in
normal Python modules as the project matures.

------------------------------------------------------------------------

## 11. Initial scope and design decisions

Keep the first version deliberately small:

-   Generate Pokémon species only.
-   Use a modest embedding dimension (for example, 16 or 32).
-   Use mean pooling for the team encoder.
-   Use a small MLP to score candidate additions.
-   Train with masked team completion and cross-entropy.
-   Support both empty-team generation and partial-team completion.
-   Keep XGBRanker as a separate evaluation and ranking component.
-   Postpone item/move prediction, attention, and REINFORCE until the
    basic pipeline works.

The central design principle is to build a reliable supervised generator
first, establish honest evaluation baselines, and then introduce
ranker-guided reward optimization as an advanced experiment.
